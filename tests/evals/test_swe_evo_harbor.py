"""Offline contract unit tests for the SWE-EVO Harbor adapter and Tier 2 CLI."""

from __future__ import annotations

import ast
import io
import json
import stat
import subprocess
import tomllib
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from tests.evals.benchmarks.docker_workflow_eval import (
    DockerBenchmarkTask,
    TrialResult,
    parse_reward_text,
    write_scorecard_artifacts,
)
from tests.evals.benchmarks.swe_evo_harbor import (
    DEFAULT_TIER2_MANIFEST_PATH,
    SUPPORTED_LOG_PARSERS,
    SweEvoInstance,
    compute_swe_evo_score,
    export_swe_evo_harbor,
    extract_test_directives_from_patch,
    fetch_swe_evo_split,
    load_swe_evo_file,
    load_swe_evo_manifest,
    main,
    materialize_swe_evo_task,
    parse_swe_evo_log,
    parse_swe_evo_record,
    run_materialized_swe_evo_verifier,
    sanitize_swe_evo_repo_git,
    swe_evo_task_slug,
    verify_swe_evo_slice_matches_manifest,
    verify_swe_evo_task_anti_leakage,
)
from tests.evals.benchmarks.tier2_eval import (
    build_tier2_comparison_report,
    extract_trial_benchmark_metrics,
    render_tier2_comparison_markdown,
)
from tests.evals.benchmarks.tier2_eval import (
    main as tier2_main,
)


def _git(repo_dir: Path, *args: str) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"git {' '.join(args)} failed: {proc.stderr}"
    return proc


def _sample_record(
    *,
    instance_id: str = "demo__pkg_1.0.0_1.1.0",
    repo: str = "demo/pkg",
    base_commit: str = "1111111111111111111111111111111111111111",
    end_version_commit: str = "2222222222222222222222222222222222222222",
    start_version: str = "1.0.0",
    end_version: str = "1.1.0",
    image: str = "xingyaoww/sweb.eval.x86_64.demo_s_pkg-100",
    problem_statement: str = (
        "Release 1.1.0: add multiply(a, b) and divide(a, b) while preserving add(a, b)."
    ),
    fail_to_pass: Any = None,
    pass_to_pass: Any = None,
    patch_text: str = "",
    test_patch: str = "",
    test_cmds: Any = "pytest --continue-on-collection-errors -rA",
    log_parser: str = "parse_log_pytest",
) -> dict[str, Any]:
    return {
        "instance_id": instance_id,
        "repo": repo,
        "base_commit": base_commit,
        "end_version_commit": end_version_commit,
        "start_version": start_version,
        "end_version": end_version,
        "image": image,
        "problem_statement": problem_statement,
        "FAIL_TO_PASS": (
            json.dumps(["tests/test_ops.py::test_multiply", "tests/test_ops.py::test_divide"])
            if fail_to_pass is None
            else fail_to_pass
        ),
        "PASS_TO_PASS": (
            json.dumps(["tests/test_ops.py::test_add"])
            if pass_to_pass is None
            else pass_to_pass
        ),
        "patch": patch_text,
        "test_patch": test_patch,
        "test_cmds": test_cmds,
        "log_parser": log_parser,
    }


def _create_temp_evo_repo(
    tmp_path: Path,
    *,
    impl_source: str,
    add_future_commit: bool = False,
) -> tuple[Path, str, str, str]:
    """Create a real git repo at base_commit, optional future commit/tag, and a real test_patch."""
    repo_dir = tmp_path / "repo"
    (repo_dir / "pkg").mkdir(parents=True)
    (repo_dir / "tests").mkdir(parents=True)
    (repo_dir / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo_dir / "pkg" / "ops.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n",
        encoding="utf-8",
    )
    (repo_dir / "tests" / "__init__.py").write_text("", encoding="utf-8")
    base_test = (
        "from pkg.ops import add\n\n\n"
        "def test_add():\n"
        "    assert add(2, 3) == 5\n"
    )
    (repo_dir / "tests" / "test_ops.py").write_text(base_test, encoding="utf-8")

    _git(repo_dir, "init")
    _git(repo_dir, "config", "user.name", "Test")
    _git(repo_dir, "config", "user.email", "test@example.com")
    _git(repo_dir, "add", "-A")
    _git(repo_dir, "commit", "-m", "v1.0.0 base")
    base_sha = _git(repo_dir, "rev-parse", "HEAD").stdout.strip()

    evolved_test = (
        "from pkg.ops import add, divide, multiply\n\n\n"
        "def test_add():\n"
        "    assert add(2, 3) == 5\n\n\n"
        "def test_multiply():\n"
        "    assert multiply(6, 7) == 42\n\n\n"
        "def test_divide():\n"
        "    assert divide(8, 2) == 4\n"
    )
    (repo_dir / "tests" / "test_ops.py").write_text(evolved_test, encoding="utf-8")
    test_patch = _git(repo_dir, "diff", "tests/test_ops.py").stdout
    assert "diff --git a/tests/test_ops.py b/tests/test_ops.py" in test_patch

    end_sha = ""
    if add_future_commit:
        (repo_dir / "pkg" / "ops.py").write_text(
            "def add(a: int, b: int) -> int:\n    return a + b\n\n"
            "def multiply(a: int, b: int) -> int:\n    return a * b\n\n"
            "def divide(a: int, b: int) -> int:\n    return a // b\n",
            encoding="utf-8",
        )
        _git(repo_dir, "add", "-A")
        _git(repo_dir, "commit", "-m", "v1.1.0 future release")
        end_sha = _git(repo_dir, "rev-parse", "HEAD").stdout.strip()
        _git(repo_dir, "tag", "v1.1.0")
        _git(repo_dir, "remote", "add", "origin", "https://example.invalid/demo/pkg.git")
        _git(repo_dir, "checkout", "--force", base_sha)
    else:
        _git(repo_dir, "checkout", "--", "tests/test_ops.py")

    # Apply the agent's working tree edits on top of base_commit.
    (repo_dir / "pkg" / "ops.py").write_text(impl_source, encoding="utf-8")
    return repo_dir, base_sha, end_sha, test_patch


class TestFrozenManifest:
    def test_frozen_tier2_manifest_integrity(self) -> None:
        manifest = load_swe_evo_manifest(DEFAULT_TIER2_MANIFEST_PATH)
        assert manifest.schema_version == "olympus.tier2_manifest.v1"
        assert manifest.benchmark == "swe_evo"
        assert manifest.slice_id == "swe_evo_tier2_v1"
        assert manifest.dataset == "Fsoft-AIC/SWE-EVO"
        assert manifest.split == "test"
        assert len(manifest.tasks) == 10

        repos = {entry.repo for entry in manifest.tasks}
        assert len(repos) == 7
        parsers = {entry.log_parser for entry in manifest.tasks}
        assert parsers == SUPPORTED_LOG_PARSERS
        for entry in manifest.tasks:
            assert len(entry.base_commit) == 40
            assert len(entry.end_version_commit) == 40
            assert entry.base_commit != entry.end_version_commit
            assert entry.task_slug == swe_evo_task_slug(entry.instance_id)
            assert entry.fail_to_pass_count >= 1
            assert entry.pass_to_pass_count >= 100

    def test_manifest_verification_catches_missing_and_mismatches(self, tmp_path: Path) -> None:
        manifest = load_swe_evo_manifest(DEFAULT_TIER2_MANIFEST_PATH)
        first = manifest.tasks[0]
        matching = parse_swe_evo_record(
            _sample_record(
                instance_id=first.instance_id,
                repo=first.repo,
                base_commit=first.base_commit,
                end_version_commit=first.end_version_commit,
                image=first.image,
                log_parser=first.log_parser,
                test_cmds=first.test_cmds,
            )
        )
        matched_non_strict = verify_swe_evo_slice_matches_manifest(
            [matching], manifest, strict=False
        )
        assert len(matched_non_strict) == 1
        assert matched_non_strict[0].instance_id == first.instance_id

        with pytest.raises(ValueError, match="missing 9 manifest task"):
            verify_swe_evo_slice_matches_manifest([matching], manifest, strict=True)

        bad_commit = parse_swe_evo_record(
            _sample_record(
                instance_id=first.instance_id,
                repo=first.repo,
                base_commit="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                end_version_commit=first.end_version_commit,
                image=first.image,
                log_parser=first.log_parser,
            )
        )
        with pytest.raises(ValueError, match="base_commit"):
            verify_swe_evo_slice_matches_manifest([bad_commit], manifest, strict=False)

        bad_manifest = tmp_path / "bad_manifest.json"
        bad_manifest.write_text(
            json.dumps({"schema_version": "wrong", "tasks": []}), encoding="utf-8"
        )
        with pytest.raises(ValueError, match="tasks must be a non-empty list"):
            load_swe_evo_manifest(bad_manifest)


class TestParseLoadAndScoring:
    def test_parse_record_and_parametrized_node_ids(self) -> None:
        record = _sample_record(
            fail_to_pass=[
                "tests/test_requests.py::TestURL::test_scheme[http+unix://%2Fvar%2Frun/path-0]"
            ],
            pass_to_pass=["tests/test_requests.py::TestDict::test_basic"],
            log_parser="parse_log_pytest_options",
        )
        inst = parse_swe_evo_record(record)
        assert inst.instance_id == "demo__pkg_1.0.0_1.1.0"
        assert inst.log_parser == "parse_log_pytest_options"
        assert len(inst.fail_to_pass) == 1

    def test_parse_record_rejects_unsafe_inputs(self) -> None:
        with pytest.raises(ValueError, match="unsafe Docker image"):
            parse_swe_evo_record(_sample_record(image="repo/img;rm -rf /"))
        with pytest.raises(ValueError, match="unsupported log_parser"):
            parse_swe_evo_record(_sample_record(log_parser="unknown_parser"))
        with pytest.raises(ValueError, match="unsafe or control characters"):
            parse_swe_evo_record(_sample_record(test_cmds="pytest -rA; cat /etc/passwd"))
        with pytest.raises(ValueError, match="invalid path segment"):
            parse_swe_evo_record(
                _sample_record(test_patch="diff --git a/../escape.py b/../escape.py\n")
            )
        with pytest.raises(ValueError, match="invalid path segment"):
            parse_swe_evo_record(
                _sample_record(
                    test_patch=(
                        "diff --git a/tests/a.py b/tests/a.py\n"
                        "rename from tests/a.py\n"
                        "rename to ../escaped_by_rename.py\n"
                    )
                )
            )
        with pytest.raises(ValueError, match="invalid path segment"):
            parse_swe_evo_record(
                _sample_record(
                    test_patch=(
                        "diff --git a/tests/a.py b/tests/a.py\n"
                        "copy from tests/a.py\n"
                        "copy to ../escaped_by_copy.py\n"
                    )
                )
            )
        with pytest.raises(ValueError, match="invalid base_commit"):
            parse_swe_evo_record(_sample_record(base_commit="not-a-sha"))

    def test_patch_validator_ignores_hunk_body_dashes_and_pluses(self) -> None:
        hunk_patch = (
            "diff --git a/pkg/query.py b/pkg/query.py\n"
            "--- a/pkg/query.py\n"
            "+++ b/pkg/query.py\n"
            "@@ -1,3 +1,3 @@\n"
            " SQL = '''\n"
            "--- SELECT * FROM users; -- (unsafe chars in hunk body)\n"
            "+++ /etc/passwd; echo hi\n"
            " '''\n"
        )
        inst = parse_swe_evo_record(_sample_record(patch_text=hunk_patch))
        assert inst.patch == hunk_patch

    def test_load_jsonl_json_and_hf_fetch(self, tmp_path: Path) -> None:
        r1 = _sample_record(instance_id="demo__a_1.0_1.1")
        r2 = _sample_record(instance_id="demo__b_2.0_2.1")

        jsonl_path = tmp_path / "evo.jsonl"
        jsonl_path.write_text(json.dumps(r1) + "\n" + json.dumps(r2) + "\n", encoding="utf-8")
        assert [i.instance_id for i in load_swe_evo_file(jsonl_path)] == [
            "demo__a_1.0_1.1",
            "demo__b_2.0_2.1",
        ]

        hf_json = tmp_path / "hf_rows.json"
        hf_json.write_text(json.dumps({"rows": [{"row": r1}, {"row": r2}]}), encoding="utf-8")
        assert len(load_swe_evo_file(hf_json)) == 2

        fake_payload = json.dumps({"rows": [{"row": r1}]}).encode("utf-8")

        class _FakeResp(io.BytesIO):
            def __enter__(self) -> _FakeResp:
                return self

            def __exit__(self, *args: Any) -> None:
                return None

        with patch("urllib.request.urlopen", return_value=_FakeResp(fake_payload)):
            fetched = fetch_swe_evo_split("test", limit=1)
        assert len(fetched) == 1
        assert fetched[0].instance_id == "demo__a_1.0_1.1"

    def test_all_four_upstream_log_parsers(self) -> None:
        pytest_log = (
            "PASSED tests/test_a.py::test_one\n"
            "FAILED tests/test_a.py::test_two - AssertionError: boom\n"
            "XFAIL tests/test_a.py::test_expected\n"
        )
        m1 = parse_swe_evo_log(pytest_log, log_parser="parse_log_pytest")
        assert m1 == {
            "tests/test_a.py::test_one": "PASSED",
            "tests/test_a.py::test_two": "FAILED",
            "tests/test_a.py::test_expected": "XFAIL",
        }

        options_log = (
            "PASSED tests/test_req.py::test_path[/tmp/nested/file.txt]\n"
            "FAILED tests/test_req.py::test_url[http://example.com]\n"
        )
        m2 = parse_swe_evo_log(options_log, log_parser="parse_log_pytest_options")
        assert m2["tests/test_req.py::test_path[/file.txt]"] == "PASSED"
        assert m2["tests/test_req.py::test_url[http://example.com]"] == "FAILED"

        v2_log = (
            "\x1b[32mPASSED\x1b[0m sklearn/tests/test_m.py::test_a\n"
            "sklearn/tests/test_m.py::test_legacy PASSED\n"
        )
        m3 = parse_swe_evo_log(v2_log, log_parser="parse_log_pytest_v2")
        assert m3["sklearn/tests/test_m.py::test_a"] == "PASSED"
        assert m3["sklearn/tests/test_m.py::test_legacy"] == "PASSED"

        pydantic_log = (
            "FAILED [0.02s] tests/test_union.py::test_discriminated - AssertionError\n"
            "PASSED tests/test_union.py::test_alias\n"
        )
        m4 = parse_swe_evo_log(pydantic_log, log_parser="parse_log_pytest_pydantic")
        assert m4["tests/test_union.py::test_discriminated"] == "FAILED"
        assert m4["tests/test_union.py::test_alias"] == "PASSED"

    def test_fix_rate_and_regression_scoring(self) -> None:
        f2p = ["t::f1", "t::f2", "t::f3", "t::f4"]
        p2p = ["t::p1", "t::p2"]

        full = compute_swe_evo_score(
            {k: "PASSED" for k in (*f2p, *p2p)},
            fail_to_pass=f2p,
            pass_to_pass=p2p,
        )
        assert full.resolved is True
        assert full.fix_rate == 1.0
        assert full.f2p_pass_rate == 1.0
        assert full.p2p_pass_rate == 1.0
        assert full.status == "passed"

        partial = compute_swe_evo_score(
            {
                "t::f1": "PASSED",
                "t::f2": "PASSED",
                "t::f3": "FAILED",
                "t::p1": "PASSED",
                "t::p2": "PASSED",
            },
            fail_to_pass=f2p,
            pass_to_pass=p2p,
        )
        assert partial.resolved is False
        assert partial.fix_rate == 0.5
        assert partial.f2p_pass_rate == 0.5
        assert partial.p2p_pass_rate == 1.0
        assert partial.status == "partial_fix"

        regressed = compute_swe_evo_score(
            {
                "t::f1": "PASSED",
                "t::f2": "PASSED",
                "t::f3": "PASSED",
                "t::f4": "PASSED",
                "t::p1": "PASSED",
                "t::p2": "FAILED",
            },
            fail_to_pass=f2p,
            pass_to_pass=p2p,
        )
        assert regressed.resolved is False
        assert regressed.fix_rate == 0.0
        assert regressed.f2p_pass_rate == 1.0
        assert regressed.p2p_pass_rate == 0.5
        assert regressed.status == "regression_failed"

    def test_extract_test_directives_skips_deleted_and_non_test_files(self) -> None:
        patch_text = (
            "diff --git a/tests/test_keep.py b/tests/test_keep.py\n"
            "--- a/tests/test_keep.py\n+++ b/tests/test_keep.py\n@@ -1 +1 @@\n-a\n+b\n"
            "diff --git a/tests/test_removed.py b/tests/test_removed.py\n"
            "deleted file mode 100644\n--- a/tests/test_removed.py\n+++ /dev/null\n"
            "diff --git a/tests/fixture.json b/tests/fixture.json\n"
            "--- a/tests/fixture.json\n+++ b/tests/fixture.json\n"
        )
        directives = extract_test_directives_from_patch(
            patch_text,
            fail_to_pass=["tests/test_keep.py::test_a", "tests/test_extra.py::test_b"],
            pass_to_pass=["tests/test_removed.py::test_old"],
        )
        assert directives == ("tests/test_keep.py", "tests/test_extra.py")


class TestAntiLeakageAndMaterialization:
    def test_materialize_and_host_anti_leakage_audit(self, tmp_path: Path) -> None:
        inst = parse_swe_evo_record(
            _sample_record(
                patch_text=(
                    "diff --git a/pkg/ops.py b/pkg/ops.py\n"
                    "--- a/pkg/ops.py\n+++ b/pkg/ops.py\n@@ -1 +1 @@\n-old\n+secret_gold_impl\n"
                ),
                test_patch=(
                    "diff --git a/tests/test_ops.py b/tests/test_ops.py\n"
                    "--- a/tests/test_ops.py\n+++ b/tests/test_ops.py\n"
                    "@@ -1 +1 @@\n-old\n+secret_test_assert\n"
                ),
            )
        )
        task_dir = materialize_swe_evo_task(inst, tmp_path / swe_evo_task_slug(inst.instance_id))

        # Compatible with docker_workflow_eval.DockerBenchmarkTask
        loaded = DockerBenchmarkTask.from_dir(task_dir)
        assert loaded.agent_timeout_sec == 0.0
        assert loaded.category == "release_evolution"
        assert loaded.docker_image is None  # built from environment/Dockerfile

        # Host-side anti-leakage passes on clean materialization
        report = verify_swe_evo_task_anti_leakage(task_dir, inst)
        assert report.ok is True, report.violations

        # Verifier script is valid standalone Python 3.6+ syntax & executable
        verify_py = task_dir / "tests" / "verify_swe_evo.py"
        verify_src = verify_py.read_text(encoding="utf-8")
        ast.parse(verify_src, feature_version=(3, 6))
        assert "from __future__ import annotations" not in verify_src
        assert ".is_relative_to(" not in verify_src
        assert "capture_output=" not in verify_src
        assert "text=True" not in verify_src
        assert bool(verify_py.stat().st_mode & stat.S_IXUSR)

        task_toml = tomllib.loads((task_dir / "task.toml").read_text(encoding="utf-8"))
        assert task_toml["metadata"]["benchmark"] == "swe_evo"
        assert task_toml["agent"]["timeout_sec"] == 0

        # Tampering / leakage triggers host anti-leakage violation
        (task_dir / "environment" / "test_patch.diff").write_text("leaked", encoding="utf-8")
        (task_dir / "instruction.md").write_text(
            f"Do not look at {inst.end_version_commit}\n", encoding="utf-8"
        )
        bad_report = verify_swe_evo_task_anti_leakage(task_dir, inst)
        assert bad_report.ok is False
        assert any("environment/ must contain only Dockerfile" in v for v in bad_report.violations)
        assert any("end_version_commit" in v for v in bad_report.violations)

    def test_sanitize_real_git_repo_strips_future_commit_tags_and_remotes(
        self, tmp_path: Path
    ) -> None:
        repo_dir, base_sha, end_sha, _ = _create_temp_evo_repo(
            tmp_path,
            impl_source="def add(a: int, b: int) -> int:\n    return a + b\n",
            add_future_commit=True,
        )
        # Before sanitization, future commit & tag are reachable.
        assert (
            subprocess.run(
                ["git", "cat-file", "-e", f"{end_sha}^{{commit}}"],
                cwd=str(repo_dir),
                check=False,
            ).returncode
            == 0
        )

        summary = sanitize_swe_evo_repo_git(
            repo_dir,
            expected_base_sha=base_sha,
            forbidden_commits=[end_sha],
            forbidden_tags=["v1.1.0"],
        )
        assert summary["head"] == base_sha
        assert summary["commit_count"] == 1
        assert summary["ref_count"] == 0
        assert summary["remote_count"] == 0

        # Future commit is physically gone from .git/objects.
        assert (
            subprocess.run(
                ["git", "cat-file", "-e", f"{end_sha}^{{commit}}"],
                cwd=str(repo_dir),
                check=False,
            ).returncode
            != 0
        )


class TestVerifierEndToEnd:
    def _materialize_for_repo(
        self, tmp_path: Path, base_sha: str, test_patch: str
    ) -> tuple[SweEvoInstance, Path]:
        inst = parse_swe_evo_record(
            _sample_record(
                base_commit=base_sha,
                end_version_commit="ffffffffffffffffffffffffffffffffffffffff",
                test_patch=test_patch,
                test_cmds="pytest -rA --tb=short --color=no",
            )
        )
        task_dir = materialize_swe_evo_task(inst, tmp_path / "task")
        return inst, task_dir

    def test_verifier_full_pass_partial_fix_and_regression(self, tmp_path: Path) -> None:
        # 1) Full pass -> reward == 1.0, resolved == True
        repo1, base1, _, patch1 = _create_temp_evo_repo(
            tmp_path / "full",
            impl_source=(
                "def add(a: int, b: int) -> int:\n    return a + b\n\n"
                "def multiply(a: int, b: int) -> int:\n    return a * b\n\n"
                "def divide(a: int, b: int) -> int:\n    return a // b\n"
            ),
        )
        # Simulate agent tampering with existing test file before verifier resets it.
        (repo1 / "tests" / "test_ops.py").write_text(
            "def test_add():\n    assert True\n", encoding="utf-8"
        )
        _, task1 = self._materialize_for_repo(tmp_path / "full", base1, patch1)
        proc1 = run_materialized_swe_evo_verifier(
            task1,
            repo_dir=repo1,
            reward_file=tmp_path / "full" / "reward.txt",
            result_file=tmp_path / "full" / "result.json",
        )
        assert proc1.returncode == 0, proc1.stderr
        assert parse_reward_text((tmp_path / "full" / "reward.txt").read_text()) == 1.0
        res1 = json.loads((tmp_path / "full" / "result.json").read_text())
        assert res1["metrics"]["resolved"] is True
        assert res1["metrics"]["fix_rate"] == 1.0
        assert res1["metrics"]["p2p_pass_rate"] == 1.0
        assert "OLYMPUS_BENCHMARK_METRICS=" in proc1.stdout

        # 2) Partial fix (1/2 F2P pass, 0 P2P fail) -> reward == 0.5, resolved == False
        repo2, base2, _, patch2 = _create_temp_evo_repo(
            tmp_path / "partial",
            impl_source=(
                "def add(a: int, b: int) -> int:\n    return a + b\n\n"
                "def multiply(a: int, b: int) -> int:\n    return a * b\n\n"
                "def divide(a: int, b: int) -> int:\n    return 0\n"
            ),
        )
        _, task2 = self._materialize_for_repo(tmp_path / "partial", base2, patch2)
        proc2 = run_materialized_swe_evo_verifier(
            task2,
            repo_dir=repo2,
            reward_file=tmp_path / "partial" / "reward.txt",
            result_file=tmp_path / "partial" / "result.json",
        )
        assert proc2.returncode == 0
        assert parse_reward_text((tmp_path / "partial" / "reward.txt").read_text()) == 0.5
        res2 = json.loads((tmp_path / "partial" / "result.json").read_text())
        assert res2["status"] == "partial_fix"
        assert res2["metrics"]["fix_rate"] == 0.5
        assert res2["metrics"]["f2p_passed"] == 1
        assert res2["metrics"]["f2p_total"] == 2
        assert res2["metrics"]["p2p_pass_rate"] == 1.0

        # 3) P2P regression -> fix_rate forced to 0.0 even when both F2P pass!
        repo3, base3, _, patch3 = _create_temp_evo_repo(
            tmp_path / "regressed",
            impl_source=(
                "def add(a: int, b: int) -> int:\n    return a - b\n\n"
                "def multiply(a: int, b: int) -> int:\n    return a * b\n\n"
                "def divide(a: int, b: int) -> int:\n    return a // b\n"
            ),
        )
        _, task3 = self._materialize_for_repo(tmp_path / "regressed", base3, patch3)
        proc3 = run_materialized_swe_evo_verifier(
            task3,
            repo_dir=repo3,
            reward_file=tmp_path / "regressed" / "reward.txt",
            result_file=tmp_path / "regressed" / "result.json",
        )
        assert proc3.returncode == 0
        assert parse_reward_text((tmp_path / "regressed" / "reward.txt").read_text()) == 0.0
        res3 = json.loads((tmp_path / "regressed" / "result.json").read_text())
        assert res3["status"] == "regression_failed"
        assert res3["metrics"]["f2p_pass_rate"] == 1.0
        assert res3["metrics"]["p2p_pass_rate"] == 0.0
        assert res3["metrics"]["fix_rate"] == 0.0

    def test_verifier_timeout_writes_zero_reward(self, tmp_path: Path) -> None:
        repo, base_sha, _, test_patch = _create_temp_evo_repo(
            tmp_path,
            impl_source="def add(a: int, b: int) -> int:\n    return a + b\n",
        )
        inst = parse_swe_evo_record(
            _sample_record(
                base_commit=base_sha,
                test_patch=test_patch,
                test_cmds="pytest -rA --tb=short --color=no",
            )
        )
        task_dir = materialize_swe_evo_task(inst, tmp_path / "task")
        spec_path = task_dir / "tests" / "spec.json"
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        assert spec["timeout_run"] >= 600

        import importlib.util

        mod_spec = importlib.util.spec_from_file_location(
            "verify_swe_evo_under_test", task_dir / "tests" / "verify_swe_evo.py"
        )
        assert mod_spec and mod_spec.loader
        mod = importlib.util.module_from_spec(mod_spec)
        mod_spec.loader.exec_module(mod)

        real_run = subprocess.run

        def _fake_run(argv: Any, *args: Any, **kwargs: Any) -> Any:
            is_pytest = bool(
                argv
                and (
                    "pytest" in str(argv[0])
                    or (len(argv) > 2 and argv[1] == "-m" and argv[2] == "pytest")
                )
            )
            if is_pytest:
                raise subprocess.TimeoutExpired(
                    cmd=argv, timeout=60, output=b"partial", stderr=b"stuck"
                )
            return real_run(argv, *args, **kwargs)

        reward_file = tmp_path / "timeout_reward.txt"
        result_file = tmp_path / "timeout_result.json"
        with patch.object(mod.subprocess, "run", side_effect=_fake_run):
            rc = mod.verify(
                spec_path=spec_path,
                test_patch_path=task_dir / "tests" / "test_patch.diff",
                repo_dir=repo,
                reward_file=reward_file,
                result_file=result_file,
            )
        assert rc == 0
        assert parse_reward_text(reward_file.read_text()) == 0.0
        payload = json.loads(result_file.read_text())
        assert payload["status"] == "verifier_timeout"
        assert payload["test_run"]["timed_out"] is True
        assert payload["metrics"]["fix_rate"] == 0.0

    def test_verifier_resets_committed_test_edits_renames_and_symlinks(
        self, tmp_path: Path
    ) -> None:
        # (a) Agent modifies existing test file AND commits it; verifier restores base_commit.
        repo_a, base_a, _, patch_a = _create_temp_evo_repo(
            tmp_path / "committed",
            impl_source=(
                "def add(a: int, b: int) -> int:\n    return a + b\n\n"
                "def multiply(a: int, b: int) -> int:\n    return a * b\n\n"
                "def divide(a: int, b: int) -> int:\n    return a // b\n"
            ),
        )
        (repo_a / "tests" / "test_ops.py").write_text(
            "def test_tampered():\n    assert True\n", encoding="utf-8"
        )
        _git(repo_a, "add", "-A")
        _git(repo_a, "commit", "-m", "agent committed edited tests")
        _, task_a = self._materialize_for_repo(tmp_path / "committed", base_a, patch_a)
        proc_a = run_materialized_swe_evo_verifier(
            task_a,
            repo_dir=repo_a,
            reward_file=tmp_path / "committed" / "reward.txt",
            result_file=tmp_path / "committed" / "result.json",
        )
        assert proc_a.returncode == 0, proc_a.stderr
        assert parse_reward_text((tmp_path / "committed" / "reward.txt").read_text()) == 1.0

        # (b) test_patch adds a new file while agent planted a symlink pointing to pkg/ops.py.
        repo_b, base_b, _, _ = _create_temp_evo_repo(
            tmp_path / "symlink",
            impl_source=(
                "def add(a: int, b: int) -> int:\n    return a + b\n\n"
                "def multiply(a: int, b: int) -> int:\n    return a * b\n"
            ),
        )
        new_test_patch = (
            "diff --git a/tests/test_new.py b/tests/test_new.py\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            "+++ b/tests/test_new.py\n"
            "@@ -0,0 +1,4 @@\n"
            "+from pkg.ops import multiply\n"
            "+\n"
            "+def test_multiply():\n"
            "+    assert multiply(3, 4) == 12\n"
        )
        (repo_b / "tests" / "test_new.py").symlink_to("../pkg/ops.py")
        inst_b = parse_swe_evo_record(
            _sample_record(
                base_commit=base_b,
                fail_to_pass=["tests/test_new.py::test_multiply"],
                pass_to_pass=["tests/test_ops.py::test_add"],
                test_patch=new_test_patch,
                test_cmds="pytest -rA --tb=short --color=no",
            )
        )
        task_b = materialize_swe_evo_task(inst_b, tmp_path / "symlink" / "task")
        proc_b = run_materialized_swe_evo_verifier(
            task_b,
            repo_dir=repo_b,
            reward_file=tmp_path / "symlink" / "reward.txt",
            result_file=tmp_path / "symlink" / "result.json",
        )
        assert proc_b.returncode == 0, proc_b.stderr
        assert (repo_b / "pkg" / "ops.py").is_file()
        assert parse_reward_text((tmp_path / "symlink" / "reward.txt").read_text()) == 1.0

        # (c) test_patch renames tests/test_ops.py -> tests/test_ops_v2.py with existing target.
        repo_c, base_c, _, _ = _create_temp_evo_repo(
            tmp_path / "rename",
            impl_source="def add(a: int, b: int) -> int:\n    return a + b\n",
        )
        rename_patch = (
            "diff --git a/tests/test_ops.py b/tests/test_ops_v2.py\n"
            "similarity index 100%\n"
            "rename from tests/test_ops.py\n"
            "rename to tests/test_ops_v2.py\n"
        )
        (repo_c / "tests" / "test_ops_v2.py").write_text(
            "# conflicting agent file\n", encoding="utf-8"
        )
        inst_c = parse_swe_evo_record(
            _sample_record(
                base_commit=base_c,
                fail_to_pass=["tests/test_ops_v2.py::test_add"],
                pass_to_pass=[],
                test_patch=rename_patch,
                test_cmds="pytest -rA --tb=short --color=no",
            )
        )
        task_c = materialize_swe_evo_task(inst_c, tmp_path / "rename" / "task")
        proc_c = run_materialized_swe_evo_verifier(
            task_c,
            repo_dir=repo_c,
            reward_file=tmp_path / "rename" / "reward.txt",
            result_file=tmp_path / "rename" / "result.json",
        )
        assert proc_c.returncode == 0, proc_c.stderr
        assert parse_reward_text((tmp_path / "rename" / "reward.txt").read_text()) == 1.0


class TestCliAndTier2Comparison:
    def test_swe_evo_cli_dry_run_and_export(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        rc = main(["--tier2-slice", "--dry-run"])
        assert rc == 0
        plan = json.loads(capsys.readouterr().out)
        assert plan["dry_run"] is True
        assert plan["slice_id"] == "swe_evo_tier2_v1"
        assert plan["task_count"] == 10
        assert len(plan["instance_ids"]) == 10

        input_path = tmp_path / "records.jsonl"
        input_path.write_text(json.dumps(_sample_record()) + "\n", encoding="utf-8")
        out_dir = tmp_path / "harbor_out"
        rc_export = main(["--input", str(input_path), "--output", str(out_dir)])
        assert rc_export == 0
        summary = json.loads(capsys.readouterr().out)
        assert summary["tasks_written"] == 1
        assert Path(summary["task_dirs"][0]).is_dir()

        # export_swe_evo_harbor direct call with limit=0
        empty = export_swe_evo_harbor([parse_swe_evo_record(_sample_record())], out_dir, limit=0)
        assert empty.tasks_written == 0

    def test_tier2_cli_dry_run_and_comparison_report(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        rc = tier2_main(["--suite", "all", "--dry-run", "--model", "gemini-4-neon"])
        assert rc == 0
        plan = json.loads(capsys.readouterr().out)
        assert plan["dry_run"] is True
        assert [s["suite"] for s in plan["suites"]] == ["featurebench", "swe_evo"]
        assert plan["suites"][0]["task_count"] == 12
        assert plan["suites"][1]["task_count"] == 10
        assert [a["label"] for a in plan["arms"]] == ["pure_pi", "olympus"]
        assert plan["anti_leakage"]["strip_git_history"] is True
        assert plan["anti_leakage"]["network"] == "isolated"
        assert plan["execution_policy"]["agent_timeout"] == "unlimited (0)"
        assert plan["execution_policy"]["stall_detection"]["enabled"] is True

        # Build synthetic pure_pi vs olympus trials (including a partial fix and a stalled trial)
        t1_pi_dir = tmp_path / "t1_pi"
        t1_pi_dir.mkdir()
        (t1_pi_dir / "verifier.log").write_text(
            'OLYMPUS_BENCHMARK_METRICS={"benchmark":"swe_evo","resolved":false,"fix_rate":0.5,'
            '"f2p_passed":2,"f2p_total":4,"f2p_pass_rate":0.5,"p2p_passed":10,"p2p_total":10,'
            '"p2p_pass_rate":1.0,"status":"partial_fix"}\n',
            encoding="utf-8",
        )
        t1_oly_dir = tmp_path / "t1_oly"
        t1_oly_dir.mkdir()
        (t1_oly_dir / "verifier.log").write_text(
            'OLYMPUS_BENCHMARK_METRICS={"benchmark":"swe_evo","resolved":true,"fix_rate":1.0,'
            '"f2p_passed":4,"f2p_total":4,"f2p_pass_rate":1.0,"p2p_passed":10,"p2p_total":10,'
            '"p2p_pass_rate":1.0,"status":"passed"}\n',
            encoding="utf-8",
        )

        def _trial(
            task_id: str,
            arm: str,
            workflow: str,
            resolved: bool,
            reward: float,
            status: str,
            failure_category: str,
            tokens: int,
            sec: float,
            artifact_dir: str = "",
            stall_reason: str = "",
        ) -> TrialResult:
            return TrialResult(
                task_id=task_id,
                category="release_evolution",
                arm=arm,
                workflow=workflow,
                model="gemini-4-neon",
                image="demo:latest",
                resolved=resolved,
                reward=reward,
                status=status,
                failure_category=failure_category,
                run_id="r1",
                setup_duration_sec=5.0,
                agent_duration_sec=sec,
                verifier_duration_sec=12.0,
                total_duration_sec=sec + 17.0,
                token_usage={
                    "input_tokens": tokens // 2,
                    "output_tokens": tokens // 2,
                    "total_tokens": tokens,
                    "cache_read_tokens": 0,
                },
                estimated_cost=None,
                cost_currency=None,
                patch_lines=40,
                patch_files=["pkg/ops.py"],
                node_trace=[],
                last_node="",
                failure_excerpt="",
                verifier_tail="",
                artifact_dir=artifact_dir,
                stall_reason=stall_reason,
            )

        trials = [
            _trial(
                "task-1",
                "pure_pi",
                "pure_pi",
                False,
                0.5,
                "completed",
                "verifier_failed",
                10000,
                120.0,
                str(t1_pi_dir),
            ),
            _trial(
                "task-1",
                "olympus",
                "pstack_craft",
                True,
                1.0,
                "completed",
                "passed",
                15000,
                180.0,
                str(t1_oly_dir),
            ),
            _trial(
                "task-2",
                "pure_pi",
                "pure_pi",
                False,
                0.0,
                "stalled",
                "stalled",
                8000,
                600.0,
                stall_reason="idle 600s",
            ),
            _trial(
                "task-2",
                "olympus",
                "pstack_craft",
                True,
                1.0,
                "completed",
                "passed",
                14000,
                200.0,
            ),
        ]

        # Direct metric extraction & comparison report
        m_pi = extract_trial_benchmark_metrics(trials[0], suite="swe_evo")
        assert m_pi.source == "verifier.log"
        assert m_pi.fix_rate == 0.5
        assert m_pi.p2p_pass_rate == 1.0

        report = build_tier2_comparison_report(
            "swe_evo",
            trials,
            slice_id="swe_evo_tier2_v1",
            arm_order=["olympus", "pure_pi"],
        )
        assert report["arm_summaries"]["olympus"]["resolved_rate"] == 1.0
        assert report["arm_summaries"]["olympus"]["fix_rate"] == 1.0
        assert report["arm_summaries"]["pure_pi"]["resolved_rate"] == 0.0
        assert report["arm_summaries"]["pure_pi"]["fix_rate"] == 0.25
        assert report["arm_summaries"]["pure_pi"]["stalled"] == 1
        assert report["head_to_head"]["fix_rate_delta"] == 0.75
        md = render_tier2_comparison_markdown(report)
        assert "Fix Rate" in md
        assert "F2P Pass" in md
        assert "P2P Pass" in md
        assert "olympus" in md
        assert "pure_pi" in md

        # End-to-end --report-from scorecard.json CLI
        scorecard_json, _, _ = write_scorecard_artifacts(
            tmp_path / "run_out", trials, arm_order=["olympus", "pure_pi"]
        )
        report_out = tmp_path / "report_out"
        rc_rep = tier2_main(
            [
                "--suite",
                "swe_evo",
                "--report-from",
                str(scorecard_json),
                "--output",
                str(report_out),
            ]
        )
        assert rc_rep == 0
        rep_meta = json.loads(capsys.readouterr().out)
        assert Path(rep_meta["comparison_json"]).is_file()
        assert Path(rep_meta["comparison_md"]).is_file()

    def test_prefilter_skips_unselected_invalid_rows_limit_bounds_and_p2p_fallback(
        self, tmp_path: Path
    ) -> None:
        manifest = load_swe_evo_manifest(DEFAULT_TIER2_MANIFEST_PATH)
        first = manifest.tasks[0]
        good_row = _sample_record(
            instance_id=first.instance_id,
            repo=first.repo,
            base_commit=first.base_commit,
            end_version_commit="",  # verify manifest backfills end_version_commit
            image=first.image,
            log_parser=first.log_parser,
            test_cmds=first.test_cmds,
        )
        bad_unselected_row = _sample_record(
            instance_id="other__unselected_1.0_2.0",
            fail_to_pass=[],
            log_parser="non_pytest_parser",
        )
        split_jsonl = tmp_path / "full_split.jsonl"
        split_jsonl.write_text(
            json.dumps(bad_unselected_row) + "\n" + json.dumps(good_row) + "\n",
            encoding="utf-8",
        )

        # Prefiltering skips unselected invalid row without raising.
        loaded = load_swe_evo_file(split_jsonl, instance_ids=[first.instance_id])
        assert len(loaded) == 1
        matched = verify_swe_evo_slice_matches_manifest(loaded, manifest, strict=False)
        assert matched[0].end_version_commit == first.end_version_commit

        # Negative/zero --limit bounds fail closed with exit code 2.
        assert main(["--tier2-slice", "--dry-run", "--limit", "-1"]) == 2
        assert tier2_main(["--suite", "swe_evo", "--dry-run", "--limit", "0"]) == 2
        assert tier2_main(["--suite", "swe_evo", "--dry-run", "--limit", "-2"]) == 2

        # Fallback SWE-EVO partial fix (0 < reward < 1) preserves p2p_pass_rate == 1.0.
        partial_trial = TrialResult(
            task_id="t-partial",
            category="release_evolution",
            arm="pure_pi",
            workflow="pure_pi",
            model="demo",
            image="demo:latest",
            resolved=False,
            reward=0.4,
            status="completed",
            failure_category="verifier_failed",
            run_id="r1",
            setup_duration_sec=1.0,
            agent_duration_sec=10.0,
            verifier_duration_sec=2.0,
            total_duration_sec=13.0,
            token_usage={
                "input_tokens": 100,
                "output_tokens": 50,
                "total_tokens": 150,
                "cache_read_tokens": 0,
            },
            estimated_cost=None,
            cost_currency=None,
            patch_lines=10,
            patch_files=["a.py"],
            node_trace=[],
            last_node="",
            failure_excerpt="",
            verifier_tail="",
            artifact_dir="",
        )
        bm = extract_trial_benchmark_metrics(partial_trial, suite="swe_evo")
        assert bm.source == "trial_fallback"
        assert bm.fix_rate == 0.4
        assert bm.p2p_pass_rate == 1.0

    def test_tier2_eval_mounts_host_uv_cache_and_python_dirs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from tests.evals.benchmarks import tier2_eval as tier2_mod

        fake_home = tmp_path / "home"
        uv_cache = fake_home / ".cache" / "uv"
        uv_python = fake_home / ".local" / "share" / "uv" / "python"
        uv_cache.mkdir(parents=True)
        uv_python.mkdir(parents=True)
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

        tasks_root = tmp_path / "tasks"
        out_dir = tmp_path / "out"
        manifest = load_swe_evo_manifest()
        first_slug = manifest.task_slugs[0]
        task_dir = tasks_root / first_slug
        (task_dir / "environment").mkdir(parents=True)
        (task_dir / "tests").mkdir(parents=True)
        (task_dir / "instruction.md").write_text("demo\n", encoding="utf-8")
        (task_dir / "task.toml").write_text("[metadata]\n", encoding="utf-8")
        (task_dir / "tests" / "test.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")

        captured: list[Any] = []

        class _FakeEvaluator:
            def __init__(self, options: Any) -> None:
                captured.append(options)

            async def run_matrix(self, tasks: Any, arms: Any, concurrency: int = 1) -> list[Any]:
                return []

        monkeypatch.setattr(tier2_mod, "DockerWorkflowEvaluator", _FakeEvaluator)
        rc = tier2_main(
            [
                "--suite",
                "swe_evo",
                "--tasks-root",
                str(tasks_root),
                "--output",
                str(out_dir),
                "--limit",
                "1",
            ]
        )
        assert rc == 0
        assert len(captured) == 1
        assert captured[0].uv_cache_dir == uv_cache.resolve()
        assert captured[0].uv_python_dir == uv_python.resolve()

    def test_tier2_eval_driver_codebuddy_and_task_filter_dry_run(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        manifest = load_swe_evo_manifest()
        target_slug = next(s for s in manifest.task_slugs if "pydantic" in s)
        rc = tier2_main(
            [
                "--suite",
                "swe_evo",
                "--driver",
                "codebuddy",
                "--model",
                "deepseek-v4.1-flash",
                "--provider",
                "control_gateway",
                "--control-model",
                "control-model-fast",
                "--task",
                target_slug,
                "--dry-run",
            ]
        )
        assert rc == 0
        plan = json.loads(capsys.readouterr().out)
        assert plan["suites"][0]["task_slugs"] == [target_slug]
        arms = {arm["label"]: arm for arm in plan["arms"]}
        assert set(arms) == {"pure_codebuddy", "olympus"}
        assert arms["pure_codebuddy"]["workflow"] == "pure_codebuddy"
        assert arms["pure_codebuddy"]["model"] == "deepseek-v4.1-flash"
        assert arms["pure_codebuddy"]["provider"] is None
        assert arms["olympus"]["workflow"] == "pstack_craft"
        assert arms["olympus"]["provider"] == "control_gateway"
        assert arms["olympus"]["model"] == "control-model-fast"
        assert arms["olympus"]["stage_driver"] == "codebuddy@deepseek-v4.1-flash"
        assert arms["olympus"]["worker_driver"] == "codebuddy@deepseek-v4.1-flash"
        assert arms["olympus"]["reviewer_driver"] == "codebuddy@deepseek-v4.1-flash"

    def test_tier2_eval_rejects_unknown_task_slug(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        rc = tier2_main(
            [
                "--suite",
                "swe_evo",
                "--task",
                "nonexistent-task-slug",
                "--dry-run",
            ]
        )
        assert rc == 2
        assert "not in manifest" in capsys.readouterr().err

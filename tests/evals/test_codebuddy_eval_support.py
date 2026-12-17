"""Unit tests for CodeBuddy host layout discovery, bare baseline, and relay wiring."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest

from tests.evals.benchmarks.docker_workflow_eval import (
    DEFAULT_CODEBUDDY_AUTH_CONTAINER_PATH,
    DEFAULT_CODEBUDDY_AUTH_REL_DIR,
    DEFAULT_CODEBUDDY_NODE_SHIM_DIR,
    DEFAULT_CODEBUDDY_WRAPPER_CONTAINER_PATH,
    PURE_CODEBUDDY_WORKFLOW,
    DockerWorkflowEvaluator,
    EvalRunOptions,
    WorkflowArmSpec,
    _arm_inferred_driver_model,
    _arm_needs_codebuddy,
    _arm_needs_pi,
    _arm_requires_codebuddy,
    _arm_requires_pi,
    _arm_uses_opencode,
    _discover_host_node_bin,
    _extract_codebuddy_auth_secrets,
    build_pure_codebuddy_command,
    build_session_start_command,
    discover_host_codebuddy_layout,
    parse_pure_codebuddy_jsonl,
)
from tests.evals.benchmarks.local_docker_judge import CmdResult


class TestDiscoverHostCodeBuddyLayout:
    def test_discovers_symlinked_pkg_root_node_and_auth(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_home = tmp_path / "home"
        npm_root = fake_home / ".t3" / "tools" / "codebuddy-code" / "2.191.3" / "npm"
        pkg_root = npm_root / "lib" / "node_modules" / "@tencent-ai" / "codebuddy-code"
        target_bin = pkg_root / "bin" / "codebuddy"
        target_bin.parent.mkdir(parents=True)
        (pkg_root / "package.json").write_text('{"name":"@tencent-ai/codebuddy-code"}')
        target_bin.write_text("#!/usr/bin/env node\n", encoding="utf-8")
        os.chmod(target_bin, 0o755)

        # Cross-directory absolute symlink must still resolve to minimal package root.
        cross_link = fake_home / ".local" / "bin" / "codebuddy"
        cross_link.parent.mkdir(parents=True)
        cross_link.symlink_to(target_bin)

        link_bin = npm_root / "bin" / "codebuddy"
        link_bin.parent.mkdir(parents=True)
        link_bin.symlink_to("../lib/node_modules/@tencent-ai/codebuddy-code/bin/codebuddy")

        node_bin = fake_home / ".nvm" / "versions" / "node" / "v24.18.0" / "bin" / "node"
        node_bin.parent.mkdir(parents=True)
        node_bin.write_text("#!/bin/sh\n", encoding="utf-8")
        os.chmod(node_bin, 0o755)

        auth_file = (
            fake_home
            / ".local"
            / "share"
            / "CodeBuddyExtension"
            / "Data"
            / "Public"
            / "auth"
            / "Tencent-Cloud.coding-copilot.info"
        )
        auth_file.parent.mkdir(parents=True)
        auth_file.write_text(
            json.dumps({"auth": {"accessToken": "cb-secret-token-123456"}}),
            encoding="utf-8",
        )

        monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
        monkeypatch.delenv("OLYMPUS_CODEBUDDY_BIN", raising=False)
        monkeypatch.delenv("CODEBUDDY_AUTH_FILE_PATH", raising=False)
        monkeypatch.setattr(
            "tests.evals.benchmarks.docker_workflow_eval.shutil.which",
            lambda _n: None,
        )

        layout = discover_host_codebuddy_layout()
        assert layout is not None
        assert layout.codebuddy_root_dir == pkg_root.resolve()
        assert layout.codebuddy_rel_exec == "bin/codebuddy"
        assert layout.node_bin_dir == node_bin.parent.resolve()
        assert layout.auth_file == auth_file.resolve()

        # Cross-directory absolute symlink resolves cleanly to the same minimal package root.
        cross_layout = discover_host_codebuddy_layout(codebuddy_bin=cross_link)
        assert cross_layout is not None
        assert cross_layout.codebuddy_root_dir == pkg_root.resolve()
        assert cross_layout.codebuddy_rel_exec == "bin/codebuddy"

        # Isolated nvm node is preferred over system /usr/bin/node.
        monkeypatch.setattr(
            "tests.evals.benchmarks.docker_workflow_eval.shutil.which",
            lambda n: "/usr/bin/node" if n == "node" else None,
        )
        assert _discover_host_node_bin() == node_bin.resolve()

        secrets = _extract_codebuddy_auth_secrets(layout.auth_file)
        assert "cb-secret-token-123456" in secrets

    def test_refuses_pi_agent_auth_or_secret_dirs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_home = tmp_path / "home"
        pi_auth = fake_home / ".pi" / "agent" / "auth.json"
        pi_auth.parent.mkdir(parents=True)
        pi_auth.write_text('{"google": {"token": "never-touch"}}', encoding="utf-8")

        cb_bin = fake_home / "tools" / "cb" / "bin" / "codebuddy"
        cb_bin.parent.mkdir(parents=True)
        cb_bin.write_text("#!/usr/bin/env node\n", encoding="utf-8")
        os.chmod(cb_bin, 0o755)

        node_bin = fake_home / "tools" / "node" / "bin" / "node"
        node_bin.parent.mkdir(parents=True)
        node_bin.write_text("#!/bin/sh\n", encoding="utf-8")
        os.chmod(node_bin, 0o755)

        monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
        layout = discover_host_codebuddy_layout(
            codebuddy_bin=cb_bin,
            node_bin=node_bin,
            auth_file=pi_auth,
        )
        assert layout is not None
        assert layout.auth_file is None

        # CodeBuddy binary inside ~/.codebuddy must be refused to prevent mounting secret dir.
        bad_cb = fake_home / ".codebuddy" / "bin" / "codebuddy"
        bad_cb.parent.mkdir(parents=True)
        bad_cb.write_text("#!/usr/bin/env node\n", encoding="utf-8")
        assert discover_host_codebuddy_layout(codebuddy_bin=bad_cb, node_bin=node_bin) is None


class TestPureCodeBuddyArmAndCommands:
    def test_arm_detection_and_effective_model(self, tmp_path: Path) -> None:
        bare = WorkflowArmSpec.parse(
            "pure_codebuddy=pure_codebuddy@deepseek-v4.1-flash",
            default_provider="bailian_qianwen",
            default_base_url="http://127.0.0.1:8788/p/bailian_qianwen/v1",
        )
        assert bare.runner == PURE_CODEBUDDY_WORKFLOW
        assert bare.is_pure_codebuddy is True
        assert bare.is_bare is True
        assert bare.is_bare_pi is False
        assert bare.provider is None
        assert bare.base_url is None
        assert _arm_needs_pi(bare) is False
        assert _arm_requires_pi(bare) is False
        assert _arm_uses_opencode(bare) is False
        assert _arm_requires_codebuddy(bare) is True
        assert _arm_needs_codebuddy(bare) is True

        olympus = WorkflowArmSpec(
            label="olympus",
            workflow="pstack_craft",
            provider="bailian_qianwen",
            model="qwen3.8-flash",
            stage_driver="codebuddy@deepseek-v4.1-flash",
            worker_driver="codebuddy@deepseek-v4.1-flash",
            reviewer_driver="codebuddy@deepseek-v4.1-flash",
        )
        assert _arm_needs_pi(olympus) is False
        assert _arm_requires_pi(olympus) is False
        assert _arm_uses_opencode(olympus) is False
        assert _arm_requires_codebuddy(olympus) is True
        assert _arm_inferred_driver_model(olympus) == "deepseek-v4.1-flash"

        # Auto arms must NOT activate CodeBuddy when a higher-priority driver (pi/opencode) exists.
        auto_arm = WorkflowArmSpec(label="auto_olympus", workflow="pstack_craft")
        assert _arm_requires_codebuddy(auto_arm) is False
        assert (
            _arm_needs_codebuddy(
                auto_arm, has_host_layout=True, has_higher_priority_driver=True
            )
            is False
        )
        assert (
            _arm_needs_codebuddy(
                auto_arm, has_host_layout=True, has_higher_priority_driver=False
            )
            is True
        )

        evaluator = DockerWorkflowEvaluator(EvalRunOptions(output_dir=tmp_path))
        assert evaluator._resolve_effective_model(olympus) == "deepseek-v4.1-flash"

    def test_pure_codebuddy_extra_cli_args_validation(self) -> None:
        ok_arm = WorkflowArmSpec(
            label="cb",
            workflow="pure_codebuddy",
            model="deepseek-v4.1-flash",
            extra_cli_args=("--max-turns", "40"),
        )
        cmd = build_pure_codebuddy_command(
            codebuddy_bin=DEFAULT_CODEBUDDY_WRAPPER_CONTAINER_PATH,
            arm=ok_arm,
            codebuddy_proxy_url="http://127.0.0.1:18080",
        )
        assert "--output-format stream-json" in cmd
        assert "--permission-mode bypassPermissions" in cmd
        assert "--model deepseek-v4.1-flash" in cmd
        assert "--max-turns 40" in cmd
        assert "export HOME=" not in cmd
        assert "CODEBUDDY_AUTH_FILE_PATH" not in cmd
        assert "export HTTPS_PROXY=http://127.0.0.1:18080" in cmd
        assert "NO_PROXY=127.0.0.1,localhost,::1" in cmd

        with pytest.raises(ValueError, match="unsupported pure_codebuddy"):
            WorkflowArmSpec(
                label="bad",
                workflow="pure_codebuddy",
                extra_cli_args=("--dangerously-skip",),
            )

    def test_build_session_start_command_exports_codebuddy_env(self) -> None:
        arm = WorkflowArmSpec(
            label="olympus",
            workflow="pstack_craft",
            stage_driver="codebuddy@deepseek-v4.1-flash",
            worker_driver="codebuddy@deepseek-v4.1-flash",
            reviewer_driver="codebuddy@deepseek-v4.1-flash",
        )
        cmd = build_session_start_command(
            olympus_bin="/opt/olympus/bin/olympus",
            workspace="/testbed",
            state_dir="/tmp/olympus-state",
            arm=arm,
            codebuddy_bin=DEFAULT_CODEBUDDY_WRAPPER_CONTAINER_PATH,
            codebuddy_proxy_url="http://127.0.0.1:19999",
        )
        assert f"export OLYMPUS_CODEBUDDY_BIN={DEFAULT_CODEBUDDY_WRAPPER_CONTAINER_PATH}" in cmd
        assert "CODEBUDDY_AUTH_FILE_PATH" not in cmd
        assert "export HTTPS_PROXY=http://127.0.0.1:19999" in cmd
        assert "NO_PROXY=127.0.0.1,localhost,::1" in cmd

    def test_provision_codebuddy_uses_node_only_shim_and_auth_symlink(
        self, tmp_path: Path
    ) -> None:
        pkg_root = tmp_path / "pkg"
        cb_bin = pkg_root / "bin" / "codebuddy"
        cb_bin.parent.mkdir(parents=True)
        (pkg_root / "package.json").write_text("{}")
        cb_bin.write_text("#!/usr/bin/env node\n")
        os.chmod(cb_bin, 0o755)
        node_bin = tmp_path / "node" / "bin" / "node"
        node_bin.parent.mkdir(parents=True)
        node_bin.write_text("#!/bin/sh\n")
        os.chmod(node_bin, 0o755)

        layout = discover_host_codebuddy_layout(codebuddy_bin=cb_bin, node_bin=node_bin)
        assert layout is not None
        evaluator = DockerWorkflowEvaluator(
            EvalRunOptions(output_dir=tmp_path / "out", host_codebuddy_layout=layout)
        )

        seen_cmds: list[str] = []

        class _FakeContainer:
            async def exec(self, cmd: str, **_: Any) -> CmdResult:
                seen_cmds.append(cmd)
                return CmdResult(
                    stdout=f"{DEFAULT_CODEBUDDY_WRAPPER_CONTAINER_PATH}\n",
                    stderr="",
                    exit_code=0,
                )

        bin_path = asyncio.run(
            evaluator._provision_codebuddy(
                _FakeContainer(),  # type: ignore[arg-type]
                auth_container_path=DEFAULT_CODEBUDDY_AUTH_CONTAINER_PATH,
                auth_filename="Tencent-Cloud.coding-copilot.info",
            )
        )
        assert bin_path == DEFAULT_CODEBUDDY_WRAPPER_CONTAINER_PATH
        assert len(seen_cmds) == 1
        script = seen_cmds[0]
        assert (
            f"ln -sf /opt/olympus-host-node/bin/node {DEFAULT_CODEBUDDY_NODE_SHIM_DIR}/node"
            in script
        )
        assert 'export PATH="/opt/olympus-host-node/bin:' not in script
        assert DEFAULT_CODEBUDDY_AUTH_REL_DIR in script
        assert (
            f'ln -sf {DEFAULT_CODEBUDDY_AUTH_CONTAINER_PATH} '
            '"$CB_AUTH_DIR/"Tencent-Cloud.coding-copilot.info'
        ) in script


class TestParsePureCodeBuddyJsonl:
    def test_parses_multiturn_stream_json_without_double_counting(self) -> None:
        lines = [
            json.dumps(
                {
                    "type": "system",
                    "subtype": "init",
                    "model": "deepseek-v4.1-flash",
                    "session_id": "sess-1",
                }
            ),
            # Thinking block emits zero usage; should not inflate llm_calls.
            json.dumps(
                {
                    "type": "assistant",
                    "message": {
                        "model": "deepseek-v4.1-flash",
                        "content": [{"type": "thinking", "thinking": "checking file"}],
                        "usage": {"input_tokens": 0, "output_tokens": 0},
                    },
                }
            ),
            json.dumps(
                {
                    "type": "assistant",
                    "message": {
                        "model": "deepseek-v4.1-flash",
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "tu-1",
                                "name": "Read",
                                "input": {"file_path": "hello.txt"},
                            }
                        ],
                        "usage": {
                            "input_tokens": 22574,
                            "output_tokens": 80,
                            "cache_read_input_tokens": 3328,
                            "cache_creation_input_tokens": 0,
                        },
                    },
                }
            ),
            json.dumps(
                {
                    "type": "assistant",
                    "message": {
                        "model": "deepseek-v4.1-flash",
                        "content": [{"type": "text", "text": "OLYMPUS_MAGIC_42"}],
                        "usage": {
                            "input_tokens": 22710,
                            "output_tokens": 10,
                            "cache_read_input_tokens": 22528,
                            "cache_creation_input_tokens": 0,
                        },
                    },
                }
            ),
            json.dumps(
                {
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "result": "OLYMPUS_MAGIC_42",
                    "duration_ms": 4198,
                    "num_turns": 5,
                    "usage": {
                        "input_tokens": 45284,
                        "output_tokens": 90,
                        "cache_read_input_tokens": 25856,
                        "cache_creation_input_tokens": 0,
                    },
                }
            ),
        ]
        parsed = parse_pure_codebuddy_jsonl("\n".join(lines))
        assert parsed.status == "completed"
        assert parsed.model == "deepseek-v4.1-flash"
        assert parsed.message == "OLYMPUS_MAGIC_42"
        assert parsed.llm_calls == 2
        assert parsed.tool_calls == 1
        assert parsed.token_usage["input_tokens"] == 45284
        assert parsed.token_usage["output_tokens"] == 90
        assert parsed.token_usage["cache_read_tokens"] == 25856
        assert any(ev["event_type"] == "tool.called" for ev in parsed.node_trace)

    def test_falls_back_to_result_usage_and_reports_errors(self) -> None:
        err_stream = "\n".join(
            [
                json.dumps({"type": "system", "subtype": "init", "model": "deepseek-v4.1-flash"}),
                json.dumps(
                    {
                        "type": "result",
                        "subtype": "error_during_execution",
                        "is_error": True,
                        "result": "auth failed",
                        "usage": {"input_tokens": 100, "output_tokens": 5},
                    }
                ),
            ]
        )
        parsed = parse_pure_codebuddy_jsonl(err_stream)
        assert parsed.status == "failed"
        assert "auth failed" in parsed.error
        assert parsed.token_usage["input_tokens"] == 100
        assert parsed.token_usage["output_tokens"] == 5

"""End-to-end unit tests for Hermes in Project Orchestrator mode (Phase A)."""

from __future__ import annotations

import json
import subprocess
import threading
from collections.abc import Callable, Sequence
from pathlib import Path

from olympus.core.contracts import RunStatus
from olympus.core.store import RunStore
from olympus.harness.driver import (
    ActiveTurnHandle,
    DriverRegistry,
    DriverTurnRequest,
    ExecutionDriversConfig,
    TurnOutcome,
)
from olympus.providers.base import LLMProvider, ToolSpec
from olympus.providers.types import ChatMessage, LLMResponse, ToolCall, UsageStats
from olympus.session.hermes import HermesConfig, HermesService
from olympus.session.worker_orchestrator import WorkerOrchestrator


def _init_repo_with_skill(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "hello.py").write_text("GREETING = 'hi'\n", encoding="utf-8")
    (repo / ".olympus" / "skills").mkdir(parents=True)
    (repo / ".olympus" / "skills" / "greeting_rule.md").write_text(
        "# Greeting Convention\n\nAll greetings must end with an exclamation mark.\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


class _ScriptedProvider(LLMProvider):
    def __init__(self, handler: Callable[[Sequence[ChatMessage], Sequence[ToolSpec]], LLMResponse]):
        self._handler = handler
        self.seen_system_prompts: list[str] = []
        self.seen_tool_names: list[set[str]] = []

    def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        tools: Sequence[ToolSpec] = (),
        temperature: float = 0.0,
    ) -> LLMResponse:
        if messages and messages[0].role == "system":
            self.seen_system_prompts.append(messages[0].content)
        self.seen_tool_names.append({t.name for t in tools})
        return self._handler(messages, tools)


class _FakeHandle:
    def __init__(self, cancelled: threading.Event) -> None:
        self._cancelled = cancelled

    @property
    def supports_steer(self) -> bool:
        return False

    def steer(self, guidance: str, *, source: str) -> bool:
        return False

    def cancel(self, *, reason: str) -> None:
        self._cancelled.set()


class _FakeDriver:
    name = "fake_ext"

    def __init__(self, fn: Callable[[DriverTurnRequest, threading.Event], TurnOutcome]) -> None:
        self._fn = fn
        self.requests: list[DriverTurnRequest] = []

    def run_turn(
        self,
        request: DriverTurnRequest,
        *,
        on_event: object = None,
        on_handle: Callable[[ActiveTurnHandle], None] | None = None,
    ) -> TurnOutcome:
        self.requests.append(request)
        cancelled = threading.Event()
        if on_handle is not None:
            on_handle(_FakeHandle(cancelled))
        return self._fn(request, cancelled)


def test_hermes_orchestrator_reads_skill_spawns_waits_and_promotes(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo_with_skill(repo)
    state_dir = tmp_path / "state"
    store = RunStore(state_dir / "olympus.db")

    def _worker_fn(req: DriverTurnRequest, _c: threading.Event) -> TurnOutcome:
        assert "Greeting Convention" in req.system_prompt
        (req.workspace_path / "src" / "hello.py").write_text(
            "GREETING = 'hello!'\n", encoding="utf-8"
        )
        return TurnOutcome(
            completed=True,
            stop_reason="completed",
            final_content="Updated GREETING to 'hello!' per Greeting Convention.",
            steps_taken=2,
            total_input_tokens=80,
            total_output_tokens=30,
            driver_name="fake_ext",
        )

    driver = _FakeDriver(_worker_fn)
    orch = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=state_dir,
        execution_drivers=ExecutionDriversConfig(worker_driver="fake_ext"),
        driver_registry=DriverRegistry(drivers={"fake_ext": driver}),
    )

    step = {"n": 0}
    spawned_id = {"id": ""}

    def _llm(messages: Sequence[ChatMessage], _tools: Sequence[ToolSpec]) -> LLMResponse:
        step["n"] += 1
        if step["n"] == 1:
            return LLMResponse(
                content="",
                tool_calls=(
                    ToolCall(
                        id="tc-1",
                        name="list_workflows",
                        arguments={},
                    ),
                    ToolCall(
                        id="tc-2",
                        name="spawn_worker",
                        arguments={
                            "title": "Update greeting",
                            "prompt": "Update src/hello.py greeting per project convention",
                            "write_scope": ["src/hello.py"],
                            "skill_refs": [".olympus/skills/greeting_rule.md"],
                        },
                    ),
                ),
                usage=UsageStats(input_tokens=50, output_tokens=25),
            )
        if step["n"] == 2:
            # Verify direct_agent and legacy static workflows are hidden from list_workflows
            # under Rail->Fence defaults while core alignment workflows remain visible.
            wf_out = json.loads(messages[-2].content)
            wf_names = [w["name"] for w in wf_out["workflows"]]
            assert "direct_agent" not in wf_names
            assert "repo_fast_patch" not in wf_names
            assert "spec_deliberate" in wf_names
            spawn_out = json.loads(messages[-1].content)
            spawned_id["id"] = spawn_out["worker_id"]
            return LLMResponse(
                content="",
                tool_calls=(
                    ToolCall(
                        id="tc-3",
                        name="check_workers",
                        arguments={
                            "worker_ids": [spawned_id["id"]],
                            "wait": True,
                            "wait_for": "all",
                            "wait_timeout_s": 10,
                        },
                    ),
                ),
                usage=UsageStats(input_tokens=40, output_tokens=20),
            )
        if step["n"] == 3:
            check_out = json.loads(messages[-1].content)
            assert check_out["workers"][0]["status"] == "completed"
            return LLMResponse(
                content="",
                tool_calls=(
                    ToolCall(
                        id="tc-4",
                        name="promote_worker_changes",
                        arguments={"worker_id": spawned_id["id"]},
                    ),
                ),
                usage=UsageStats(input_tokens=40, output_tokens=20),
            )
        promo_out = json.loads(messages[-1].content)
        assert promo_out["promoted"] is True
        return LLMResponse(
            content=f"Done via worker {spawned_id['id']}; promoted src/hello.py.",
            usage=UsageStats(input_tokens=30, output_tokens=15),
        )

    provider = _ScriptedProvider(_llm)
    hermes = HermesService(
        store=store,
        provider=provider,
        config=HermesConfig(workspace_root=repo, max_steps=10),
        worker_orchestrator=orch,
    )
    try:
        result, _ = hermes.send_message("Update the greeting following our project skill")
        assert "promoted src/hello.py" in result.assistant_message.content
        assert (repo / "src" / "hello.py").read_text(encoding="utf-8") == "GREETING = 'hello!'\n"

        # Preamble injected L0 skill index and Orchestrator mode, hid direct_agent from catalog
        sys_prompt = provider.seen_system_prompts[0]
        assert "Greeting Convention" in sys_prompt
        assert ".olympus/skills/greeting_rule.md" in sys_prompt
        assert "Project Orchestrator Mode (Active)" in sys_prompt
        assert "- `direct_agent`" not in sys_prompt
        assert "Last-resort direct agent" not in sys_prompt

        # Orchestrator tools present, write/shell tools still absent (strictly read-only Hermes)
        tools = provider.seen_tool_names[0]
        assert {
            "spawn_worker",
            "check_workers",
            "cancel_worker",
            "promote_worker_changes",
        }.issubset(tools)
        assert "write_file" not in tools
        assert "edit_file" not in tools
        assert "run_bash" not in tools
    finally:
        orch.shutdown()


def test_hermes_escalation_cancels_active_workers_and_gates_direct_agent(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _init_repo_with_skill(repo)
    state_dir = tmp_path / "state"
    store = RunStore(state_dir / "olympus.db")

    release = threading.Event()

    def _hanging_worker(_req: DriverTurnRequest, cancelled: threading.Event) -> TurnOutcome:
        while not cancelled.is_set() and not release.is_set():
            cancelled.wait(timeout=0.05)
        return TurnOutcome(
            completed=False, stop_reason="cancelled", final_content="", steps_taken=1
        )

    orch = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=state_dir,
        execution_drivers=ExecutionDriversConfig(worker_driver="fake_ext"),
        driver_registry=DriverRegistry(drivers={"fake_ext": _FakeDriver(_hanging_worker)}),
    )

    step = {"n": 0}

    def _llm(_messages: Sequence[ChatMessage], _tools: Sequence[ToolSpec]) -> LLMResponse:
        step["n"] += 1
        if step["n"] == 1:
            return LLMResponse(
                content="",
                tool_calls=(
                    ToolCall(
                        id="tc-1",
                        name="spawn_worker",
                        arguments={
                            "title": "Risky edit",
                            "prompt": "edit hello",
                            "write_scope": ["src/hello.py"],
                        },
                    ),
                ),
                usage=UsageStats(input_tokens=20, output_tokens=10),
            )
        return LLMResponse(
            content=(
                '[ESCALATION]{"category":"decision","risk_tier":"high",'
                '"question":"Confirm destructive migration?","options":['
                '{"id":"a","label":"Proceed","summary":"Run migration","pros":[],"cons":[]},'
                '{"id":"b","label":"Abort","summary":"Keep current schema","pros":[],"cons":[]}'
                '],"evidence":["src/hello.py:1"]}[/ESCALATION]'
            ),
            usage=UsageStats(input_tokens=20, output_tokens=20),
        )

    hermes = HermesService(
        store=store,
        provider=_ScriptedProvider(_llm),
        config=HermesConfig(
            workspace_root=repo,
            max_steps=6,
            caller_mode="zeus_supervised",
        ),
        worker_orchestrator=orch,
    )
    try:
        result, _ = hermes.send_message("Run risky migration")
        assert "[ESCALATION]" in result.assistant_message.content
        # Active worker must have been deterministically cancelled on escalation
        assert orch.active_worker_ids(thread_id=result.thread.thread_id) == []
        workers = store.list_hermes_workers(thread_id=result.thread.thread_id)
        assert len(workers) == 1
        assert workers[0].status == "cancelled"

        # Default orchestrator mode hides direct_agent (include_deprecated=False) and rejects it.
        rejected_tool_outputs: list[str] = []

        def _blocked_direct_llm(
            messages: Sequence[ChatMessage], _tools: Sequence[ToolSpec]
        ) -> LLMResponse:
            if not any(m.role == "tool" for m in messages):
                return LLMResponse(
                    content="",
                    tool_calls=(
                        ToolCall(
                            id="tc-legacy-blocked",
                            name="dispatch_run",
                            arguments={
                                "workflow_name": "direct_agent",
                                "title": "Legacy direct run",
                                "raw_input": "Run one-off legacy task",
                            },
                        ),
                    ),
                    usage=UsageStats(input_tokens=10, output_tokens=10),
                )
            rejected_tool_outputs.append(messages[-1].content)
            return LLMResponse(
                content="direct_agent is deprecated in orchestrator mode.",
                usage=UsageStats(input_tokens=10, output_tokens=10),
            )

        blocked_hermes = HermesService(
            store=store,
            provider=_ScriptedProvider(_blocked_direct_llm),
            config=HermesConfig(workspace_root=repo, max_steps=4),
            worker_orchestrator=orch,
        )
        blocked_res, _ = blocked_hermes.send_message("Try deprecated direct_agent")
        assert blocked_res.dispatched_runs == []
        assert len(rejected_tool_outputs) == 1
        assert "deprecated" in rejected_tool_outputs[0].lower()
        assert "spawn_worker" in rejected_tool_outputs[0]
        assert "spec_deliberate" in rejected_tool_outputs[0]
        assert "Choose a specialized workflow from:" not in rejected_tool_outputs[0]
        after_from = rejected_tool_outputs[0].split("from:", 1)[-1]
        assert "direct_agent" not in after_from

        # Explicit include_deprecated_workflows=True preserves opt-in backward compatibility.
        dispatched: list[str] = []

        def _legacy_llm(
            messages: Sequence[ChatMessage], _tools: Sequence[ToolSpec]
        ) -> LLMResponse:
            if not any(m.role == "tool" for m in messages):
                return LLMResponse(
                    content="",
                    tool_calls=(
                        ToolCall(
                            id="tc-legacy",
                            name="dispatch_run",
                            arguments={
                                "workflow_name": "direct_agent",
                                "title": "Legacy direct run",
                                "raw_input": "Run one-off legacy task",
                            },
                        ),
                    ),
                    usage=UsageStats(input_tokens=10, output_tokens=10),
                )
            dispatched.append(messages[-1].content)
            return LLMResponse(
                content="Dispatched legacy direct_agent.",
                usage=UsageStats(input_tokens=10, output_tokens=10),
            )

        legacy_provider = _ScriptedProvider(_legacy_llm)
        legacy_hermes = HermesService(
            store=store,
            provider=legacy_provider,
            config=HermesConfig(
                workspace_root=repo,
                max_steps=4,
                include_deprecated_workflows=True,
            ),
            worker_orchestrator=orch,
        )
        legacy_res, _ = legacy_hermes.send_message("Force legacy direct_agent")
        assert len(legacy_res.dispatched_runs) == 1
        assert legacy_res.dispatched_runs[0].workflow_name == "direct_agent"
        assert dispatched
        legacy_sys_prompt = legacy_provider.seen_system_prompts[0]
        assert "Last-resort direct agent" in legacy_sys_prompt
        assert "deprecated and disabled" not in legacy_sys_prompt
        assert "Prefer specialized workflows or `spawn_worker` over deprecated" in legacy_sys_prompt

        # Unbound spec_only thread with enable_worker_orchestration=True has no orchestrator tool,
        # so it must not inject Project Orchestrator Mode or claim direct_agent is disabled.
        unbound_provider = _ScriptedProvider(
            lambda _m, _t: LLMResponse(
                content="Spec-only ready.",
                usage=UsageStats(input_tokens=10, output_tokens=5),
            )
        )
        unbound_hermes = HermesService(
            store=store,
            provider=unbound_provider,
            config=HermesConfig(
                workspace_root=None,
                default_workspace_mode="spec_only",
                enable_worker_orchestration=True,
                max_steps=4,
            ),
        )
        unbound_hermes.send_message("Draft an architecture blueprint")
        unbound_sys_prompt = unbound_provider.seen_system_prompts[0]
        assert "Project Orchestrator Mode (Active)" not in unbound_sys_prompt
        assert "deprecated and disabled" not in unbound_sys_prompt
        assert "spawn_worker" not in unbound_provider.seen_tool_names[0]
    finally:
        release.set()
        orch.shutdown()


def test_hermes_spec_only_and_strict_scope_locks_cannot_be_bypassed_by_llm(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _init_repo_with_skill(repo)
    state_dir = tmp_path / "state"
    store = RunStore(state_dir / "olympus.db")
    driver = _FakeDriver(
        lambda _req, _c: TurnOutcome(
            completed=True, stop_reason="completed", final_content="ok", steps_taken=1
        )
    )
    orch = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=state_dir,
        execution_drivers=ExecutionDriversConfig(worker_driver="fake_ext"),
        driver_registry=DriverRegistry(drivers={"fake_ext": driver}),
    )

    from olympus.session.hermes import HermesToolkit, load_workflow_catalog

    try:
        # 1. spec_only blocks writable worker spawn and promote
        spec_tk = HermesToolkit(
            store=store,
            catalog=load_workflow_catalog(),
            run_dispatcher=lambda _req: (_ for _ in ()).throw(AssertionError("unused")),
            workspace_root=repo,
            default_workspace_mode="spec_only",
            thread_id="thr-spec",
            worker_orchestrator=orch,
        )
        out_spawn = spec_tk.execute(
            "spawn_worker",
            {"title": "Mutate", "prompt": "edit hello", "write_scope": ["src/hello.py"]},
        )
        assert out_spawn.startswith("Error:")
        assert "spec_only" in out_spawn

        out_promo = spec_tk.execute("promote_worker_changes", {"worker_id": "wrk-any"})
        assert out_promo.startswith("Error:")
        assert "spec_only" in out_promo

        # Read-only worker is still allowed under spec_only
        out_ro = spec_tk.execute(
            "spawn_worker",
            {"title": "Inspect", "prompt": "read hello", "read_only": True},
        )
        assert not out_ro.startswith("Error:")
        orch.check_workers(thread_id="thr-spec", wait=True, wait_for="all", wait_timeout_s=5.0)

        # 2. Caller-locked strict scope blocks widening, empty write_scope, and strict_scope=False
        strict_tk = HermesToolkit(
            store=store,
            catalog=load_workflow_catalog(),
            run_dispatcher=lambda _req: (_ for _ in ()).throw(AssertionError("unused")),
            workspace_root=repo,
            default_scope_paths=("src/hello.py",),
            default_scope_enforcement="strict",
            thread_id="thr-strict",
            worker_orchestrator=orch,
        )
        for bad_args in (
            {"title": "Widen", "prompt": "edit", "write_scope": ["pyproject.toml"]},
            {"title": "Empty", "prompt": "edit", "write_scope": []},
            {
                "title": "Relax",
                "prompt": "edit",
                "write_scope": ["src/hello.py"],
                "strict_scope": False,
            },
        ):
            res = strict_tk.execute("spawn_worker", bad_args)
            assert res.startswith("Error:"), f"Expected guardrail error for {bad_args}, got {res}"

        # Valid narrowed spawn succeeds with strict_scope forced True
        ok_res = strict_tk.execute(
            "spawn_worker",
            {"title": "Scoped OK", "prompt": "edit hello", "write_scope": ["src/hello.py"]},
        )
        assert not ok_res.startswith("Error:")
        wid = json.loads(ok_res)["worker_id"]
        orch.check_workers(thread_id="thr-strict", wait=True, wait_for="all", wait_timeout_s=5.0)

        # Promote cannot relax strict_scope or widen allowed_write_scope
        assert strict_tk.execute(
            "promote_worker_changes", {"worker_id": wid, "strict_scope": False}
        ).startswith("Error:")
        assert strict_tk.execute(
            "promote_worker_changes",
            {"worker_id": wid, "allowed_write_scope": ["pyproject.toml"]},
        ).startswith("Error:")
    finally:
        orch.shutdown()


def test_zeus_escalation_resume_bridge_preserves_orchestrator_tools(tmp_path: Path) -> None:
    from olympus.core.contracts import ProjectRecord
    from olympus.core.global_contracts import EscalationPacket, EscalationRuling
    from olympus.session.zeus import ZeusConfig, build_default_escalation_resume_bridge

    repo = tmp_path / "repo"
    _init_repo_with_skill(repo)
    state_dir = tmp_path / "state"
    olympus_home = tmp_path / "olympus_home"
    run_store = RunStore(state_dir / "olympus.db")
    thread = run_store.get_or_create_hermes_thread(workspace_root=repo)

    seen_tools: list[set[str]] = []

    def _llm(_messages: Sequence[ChatMessage], tools: Sequence[ToolSpec]) -> LLMResponse:
        seen_tools.append({t.name for t in tools})
        return LLMResponse(
            content="Resumed with orchestrator primitives intact.",
            usage=UsageStats(input_tokens=10, output_tokens=10),
        )

    project = ProjectRecord(
        slug="demo",
        name="Demo",
        root_path=str(repo),
        state_dir=str(state_dir),
        context_path=str(olympus_home / "projects" / "demo.md"),
    )
    packet = EscalationPacket(
        escalation_id="esc-1",
        delegation_id="del-1",
        zeus_thread_id="zthr-1",
        project_id=project.project_id,
        hermes_thread_id=thread.thread_id,
        category="decision",
        risk_tier="high",
        question_summary="Proceed with refactor?",
        artifact_hash="",
    )
    ruling = EscalationRuling(
        escalation_id=packet.escalation_id,
        action="auto_resolve",
        ruling_message="Yes, proceed.",
    )
    bridge = build_default_escalation_resume_bridge(
        provider=_ScriptedProvider(_llm),
        config=ZeusConfig(olympus_home=olympus_home, record_only=False),
    )
    res = bridge(project, packet, ruling)
    assert res.outcome == "applied"
    assert res.status == "completed"
    assert seen_tools
    assert {
        "spawn_worker",
        "check_workers",
        "cancel_worker",
        "promote_worker_changes",
    }.issubset(seen_tools[0])


def test_hermes_orchestrator_prompt_prioritizes_blueprints_before_builder(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _init_repo_with_skill(repo)
    state_dir = tmp_path / "state"
    store = RunStore(state_dir / "olympus.db")
    orch = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=state_dir,
        execution_drivers=ExecutionDriversConfig(worker_driver="fake_ext"),
        driver_registry=DriverRegistry(
            drivers={
                "fake_ext": _FakeDriver(
                    lambda _req, _cancelled: TurnOutcome(
                        completed=True, stop_reason="done", final_content="ok", steps_taken=1
                    )
                )
            }
        ),
    )

    seen_spawn_desc: list[str] = []

    def _llm(_messages: Sequence[ChatMessage], tools: Sequence[ToolSpec]) -> LLMResponse:
        for tool in tools:
            if tool.name == "spawn_worker":
                seen_spawn_desc.append(tool.description)
        return LLMResponse(
            content="Ready.",
            usage=UsageStats(input_tokens=10, output_tokens=10),
        )

    provider = _ScriptedProvider(_llm)
    hermes = HermesService(
        store=store,
        provider=provider,
        config=HermesConfig(workspace_root=repo, max_steps=4),
        worker_orchestrator=orch,
    )
    try:
        hermes.send_message("做一个类似小红书的面向 AI 工程师的 technical AI 社群产品")
        sys_prompt = provider.seen_system_prompts[0]
        assert "NEVER call `spawn_worker(worker_role=\"builder\")` directly" in sys_prompt
        assert "TaskPlan" in sys_prompt
        assert 'dispatch_run("full_sdlc_tdd")' in sys_prompt
        assert 'dispatch_run("product_blueprint")' in sys_prompt
        assert 'dispatch_run("deliberative_blueprint")' in sys_prompt
        assert "optional preset plugins" not in sys_prompt.lower()
        assert "best for smaller/cheaper models" not in sys_prompt.lower()
        assert seen_spawn_desc
        assert "blueprint/SDLC workflow first" in seen_spawn_desc[0]
    finally:
        orch.shutdown()


def test_hermes_spawn_worker_records_orch_backing_run_in_dispatched_runs(
    tmp_path: Path,
) -> None:
    """spawn_worker records the backing orch-* run in turn.dispatched_runs without duplicates."""
    repo = tmp_path / "repo"
    _init_repo_with_skill(repo)
    state_dir = tmp_path / "state"
    store = RunStore(state_dir / "olympus.db")
    orch = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=state_dir,
        execution_drivers=ExecutionDriversConfig(worker_driver="fake_ext"),
        driver_registry=DriverRegistry(
            drivers={
                "fake_ext": _FakeDriver(
                    lambda _req, _cancelled: TurnOutcome(
                        completed=True, stop_reason="done", final_content="ok", steps_taken=1
                    )
                )
            }
        ),
    )

    step = {"i": 0}

    def _llm(_messages: Sequence[ChatMessage], _tools: Sequence[ToolSpec]) -> LLMResponse:
        step["i"] += 1
        if step["i"] == 1:
            return LLMResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="tc-spawn-1",
                        name="spawn_worker",
                        arguments={
                            "title": "Worker A",
                            "prompt": "Inspect repo",
                            "worker_role": "explorer",
                            "workspace_isolation": "shared",
                            "read_only": True,
                        },
                    ),
                    ToolCall(
                        id="tc-spawn-2",
                        name="spawn_worker",
                        arguments={
                            "title": "Worker B",
                            "prompt": "Check docs",
                            "worker_role": "explorer",
                            "workspace_isolation": "shared",
                            "read_only": True,
                        },
                    ),
                ],
                usage=UsageStats(input_tokens=10, output_tokens=10),
            )
        if step["i"] == 2:
            return LLMResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="tc-wait",
                        name="check_workers",
                        arguments={"wait": True, "wait_for": "all", "wait_timeout_s": 10},
                    ),
                ],
                usage=UsageStats(input_tokens=10, output_tokens=10),
            )
        return LLMResponse(
            content="Both workers completed.",
            usage=UsageStats(input_tokens=10, output_tokens=10),
        )

    hermes = HermesService(
        store=store,
        provider=_ScriptedProvider(_llm),
        config=HermesConfig(workspace_root=repo, max_steps=6),
        worker_orchestrator=orch,
    )
    try:
        turn, _ = hermes.send_message("Run two researcher workers")
        assert len(turn.dispatched_runs) == 1
        card = turn.dispatched_runs[0]
        assert card.run_id.startswith("orch-")
        assert card.workflow_name == "hermes_orchestrator"
        assert card.status == "completed"
    finally:
        orch.shutdown()


def test_hermes_provider_error_after_spawn_preserves_error_and_marks_orch_paused(
    tmp_path: Path,
) -> None:
    """Provider error after dispatching a worker preserves stop_reason and pauses orch-* cleanly."""
    repo = tmp_path / "repo"
    _init_repo_with_skill(repo)
    state_dir = tmp_path / "state"
    store = RunStore(state_dir / "olympus.db")
    orch = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=state_dir,
        execution_drivers=ExecutionDriversConfig(worker_driver="fake_ext"),
        driver_registry=DriverRegistry(
            drivers={
                "fake_ext": _FakeDriver(
                    lambda _req, _cancelled: TurnOutcome(
                        completed=True, stop_reason="done", final_content="ok", steps_taken=1
                    )
                )
            }
        ),
    )

    step = {"i": 0}

    def _llm(_messages: Sequence[ChatMessage], _tools: Sequence[ToolSpec]) -> LLMResponse:
        step["i"] += 1
        if step["i"] == 1:
            return LLMResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="tc-spawn-err",
                        name="spawn_worker",
                        arguments={
                            "title": "Worker A",
                            "prompt": "Inspect repo",
                            "worker_role": "explorer",
                            "workspace_isolation": "shared",
                            "read_only": True,
                        },
                    ),
                ],
                usage=UsageStats(input_tokens=10, output_tokens=10),
            )
        if step["i"] == 2:
            return LLMResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="tc-wait-err",
                        name="check_workers",
                        arguments={"wait": True, "wait_for": "all", "wait_timeout_s": 10},
                    ),
                ],
                usage=UsageStats(input_tokens=10, output_tokens=10),
            )
        if step["i"] == 3:
            raise RuntimeError("401 unauthorized: invalid api key")
        if step["i"] == 4:
            return LLMResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="tc-spawn-retry",
                        name="spawn_worker",
                        arguments={
                            "title": "Worker B",
                            "prompt": "Retry inspect repo",
                            "worker_role": "explorer",
                            "workspace_isolation": "shared",
                            "read_only": True,
                        },
                    ),
                ],
                usage=UsageStats(input_tokens=10, output_tokens=10),
            )
        return LLMResponse(
            content="Retry succeeded.",
            tool_calls=[],
            usage=UsageStats(input_tokens=10, output_tokens=10),
        )

    hermes = HermesService(
        store=store,
        provider=_ScriptedProvider(_llm),
        config=HermesConfig(workspace_root=repo, max_steps=6),
        worker_orchestrator=orch,
    )
    try:
        turn, _ = hermes.send_message("Inspect repo and summarize")
        hermes.close()
        assert turn.stop_reason == "provider_error: 401 unauthorized: invalid api key"
        assert len(turn.dispatched_runs) == 1
        card = turn.dispatched_runs[0]
        assert card.run_id.startswith("orch-")
        assert card.workflow_name == "hermes_orchestrator"
        assert card.status == "paused"
        assert "provider_error: 401 unauthorized: invalid api key" in turn.assistant_message.content
        assert card.run_id in turn.assistant_message.content
        assert not turn.assistant_message.content.startswith("Dispatched ")

        # RunStore must persist PAUSED (not zombie RUNNING or terminal FAILED) so retry resumes.
        snap = store.get_run(card.run_id)
        assert snap["status"] == RunStatus.PAUSED
        status_events = [
            e for e in store.list_events(card.run_id) if e.event_type == "run.status_changed"
        ]
        assert status_events
        assert status_events[-1].payload["to"] == RunStatus.PAUSED.value
        assert "401 unauthorized: invalid api key" in str(
            status_events[-1].payload.get("reason", "")
        )

        # Subsequent retry on the same thread transitions PAUSED -> RUNNING cleanly.
        retry_turn, _ = hermes.send_message("Retry handoff", thread_id=turn.thread.thread_id)
        assert retry_turn.stop_reason == "completed"
        assert store.get_run(card.run_id)["status"] == RunStatus.RUNNING
    finally:
        orch.shutdown()


def test_hermes_spawn_worker_strips_legacy_timeout_and_max_steps_and_uses_high_default(
    tmp_path: Path,
) -> None:
    from olympus.core.contracts import DEFAULT_WORKER_TIMEOUT_S, HermesDispatchedRun
    from olympus.session.hermes import HermesToolkit, load_workflow_catalog

    repo = tmp_path / "repo"
    _init_repo_with_skill(repo)
    store = RunStore(tmp_path / "state" / "olympus.db")
    driver = _FakeDriver(
        lambda _req, _ev: TurnOutcome(
            completed=True,
            stop_reason="final_response",
            final_content="v22.0.0",
            steps_taken=2,
            driver_name="fake_ext",
        )
    )
    orch = WorkerOrchestrator(
        workspace_root=repo,
        state_dir=tmp_path / "state",
        store=store,
        driver_registry=DriverRegistry(drivers={"fake_ext": driver}),
        execution_drivers=ExecutionDriversConfig.resolve(worker_driver="fake_ext"),
    )
    toolkit = HermesToolkit(
        store=store,
        catalog=load_workflow_catalog(),
        run_dispatcher=lambda req: HermesDispatchedRun(
            run_id="run-1", title=req.title, workflow_name=req.workflow_name
        ),
        workspace_root=repo,
        thread_id="thr-strip",
        worker_orchestrator=orch,
    )
    try:
        # Legacy/hallucinated short timeout_s=60 and low max_steps=5 are ignored at boundary.
        raw = toolkit.execute(
            "spawn_worker",
            {
                "title": "Probe versions",
                "prompt": "Run node -v and git status",
                "worker_role": "ops",
                "workspace_isolation": "shared",
                "read_only": False,
                "write_scope": [],
                "timeout_s": 60,
                "max_steps": 5,
            },
        )
        payload = json.loads(raw)
        assert payload["timeout_s"] == DEFAULT_WORKER_TIMEOUT_S
        assert payload["timeout_s"] > 60

        done = orch.check_workers(
            thread_id="thr-strip",
            worker_ids=[payload["worker_id"]],
            wait=True,
            wait_for="all",
            wait_timeout_s=5.0,
        )
        assert len(done) == 1
        assert done[0].status == "completed"
        assert done[0].timeout_s == DEFAULT_WORKER_TIMEOUT_S
        assert len(driver.requests) == 1
        assert driver.requests[0].max_steps is None

        # Unknown keys are still rejected deterministically.
        bad = toolkit.execute(
            "spawn_worker",
            {
                "title": "Bad arg",
                "prompt": "noop",
                "unknown_flag": True,
            },
        )
        assert "unsupported argument(s): unknown_flag" in bad
    finally:
        orch.shutdown()

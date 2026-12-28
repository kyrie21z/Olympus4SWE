"""v0.4.0 Wave 3B-Backend tests: Rail -> Fence control-plane switch.

Covers:
1. Hermes MCP `benchmark_guard_freeze` + `benchmark_guard_evaluate` (keep/revert/tamper_rejected)
   and live `hermes.tool_called` + `benchmark_guard.*` event persistence + `hillclimb.md` alignment.
2. Natural-language requests default to Rail -> Fence (built-in `pstack/*.md` Skills + physical
   primitives), legacy static YAML workflows are opt-in only, and `spec_deliberate` (Four-Agent
   Deliberation) remains first-class.
3. Cold reconciliation (`reconcile_reason == "service_restarted_without_live_executor"`) never
   generates spurious `pause_kind="clarify"` `awaiting_user` escalation cards across
   `runner.py`, `hermes.py`, `zeus.py`, and `zeus_service.py`.
4. Optional `QuotaFallbackDriver` (`fallback_driver` / `fallback_model`) activates transparently
   in Hermes & Zeus control planes with zero side effects when unconfigured.
"""

from __future__ import annotations

import json
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from olympus.core.contracts import (
    BudgetPolicy,
    DelegationRecord,
    HermesDispatchedRun,
    HermesMessage,
    HermesThread,
    HermesTurnResult,
    ProjectRecord,
    RunMode,
    RunStatus,
)
from olympus.core.global_store import GlobalStore
from olympus.core.store import RunStore
from olympus.harness.driver import (
    DriverCapabilities,
    DriverTarget,
    DriverTurnRequest,
    QuotaFallbackDriver,
    TurnOutcome,
    register_external_driver,
    unregister_external_driver,
)
from olympus.harness.driver_provider import DriverLLMProvider
from olympus.providers.types import LLMResponse, MockLLMProvider, ToolCall, UsageStats
from olympus.session.hermes import (
    HermesConfig,
    HermesDispatchRequest,
    HermesService,
    extract_hermes_escalation_draft,
)
from olympus.session.hermes_mcp import extract_benchmark_guard_telemetry
from olympus.session.router import (
    LEGACY_STATIC_WORKFLOWS,
    classify_rail_to_fence_route,
    detect_explicit_workflow_opt_in,
)
from olympus.session.runner import (
    extract_run_pause_snapshot,
    extract_run_pause_snapshot_readonly,
)
from olympus.session.skills import (
    BUILTIN_PSTACK_SKILLS_DIR,
    discover_builtin_pstack_skills,
    load_skill_ref_contents,
)
from olympus.session.worker_orchestrator import WorkerOrchestrator
from olympus.session.zeus import ZeusConfig, ZeusService
from olympus.web.supervisor import RunSupervisor
from olympus.web.zeus_service import ZeusWebBridge


def _post_json(
    url: str,
    payload: Any,
    *,
    token: str | None = None,
) -> tuple[int, Any]:
    data = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            parsed = raw
        return exc.code, parsed


def _init_bench_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test Bot"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    (repo / "algo.py").write_text(
        "COST_MS = 100.0\n\ndef compute(x: int) -> int:\n    return x * 2\n",
        encoding="utf-8",
    )
    (repo / "bench.py").write_text(
        "import algo\nprint(f'METRIC_MS={algo.COST_MS:.2f}')\n",
        encoding="utf-8",
    )
    (repo / "test_equiv.py").write_text(
        "import algo\nassert algo.compute(21) == 42, 'broken equivalence'\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "initial benchmark baseline"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    return repo


class _FakeMcpDriver:
    """Controllable external driver advertising MCP + read-only capabilities."""

    records_usage_internally = True
    supports_read_only = True
    supports_disable_tools = True
    supports_mcp_servers = True

    def __init__(self, handler: Any, *, name: str = "pi") -> None:
        self.name = name
        self._handler = handler
        self.requests: list[DriverTurnRequest] = []
        self.capabilities = DriverCapabilities(
            native_mcp=True,
            read_only_enforcement=True,
            thinking_level=True,
        )

    def run_turn(self, request: DriverTurnRequest, **kwargs: Any) -> TurnOutcome:
        del kwargs
        self.requests.append(request)
        return self._handler(request)


class _ScriptedProvider:
    """Minimal scripted LLMProvider recording system prompts and emitting tool calls."""

    provider_name = "scripted"
    model_name = "scripted-model"

    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.seen_system_prompts: list[str] = []
        self.seen_tool_names: list[set[str]] = []
        self.seen_messages: list[list[Any]] = []

    def complete(self, messages: Any, tools: Any = (), **_kwargs: Any) -> LLMResponse:
        self.seen_messages.append(list(messages))
        if messages:
            self.seen_system_prompts.append(str(messages[0].content))
        self.seen_tool_names.append({t.name for t in tools})
        if self._responses:
            return self._responses.pop(0)
        return LLMResponse(
            content="Done.",
            usage=UsageStats(input_tokens=10, output_tokens=10),
        )


# ---------------------------------------------------------------------------
# 1. Hermes MCP benchmark_guard_freeze + benchmark_guard_evaluate
# ---------------------------------------------------------------------------


def test_hermes_mcp_benchmark_guard_freeze_keep_revert_and_tamper_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Hermes MCP exposes benchmark_guard_freeze & benchmark_guard_evaluate with live events."""
    monkeypatch.setenv("OLYMPUS_ALLOW_UNSANDBOXED_REPRO", "1")
    repo = _init_bench_repo(tmp_path / "repo")
    store = RunStore(tmp_path / "state" / "olympus.db")
    orch = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=tmp_path / "state",
    )

    live_tool_events: list[dict[str, Any]] = []
    mcp_results: dict[str, Any] = {}

    def _call_mcp(url: str, token: str, call_id: int, name: str, args: dict[str, Any]) -> Any:
        status, resp = _post_json(
            url,
            {
                "jsonrpc": "2.0",
                "id": call_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": args},
            },
            token=token,
        )
        assert status == 200
        return resp["result"]

    def _driver_handler(request: DriverTurnRequest) -> TurnOutcome:
        spec = request.mcp_servers[0]
        assert spec.url is not None
        token = request.extra_env["OLYMPUS_HERMES_MCP_TOKEN"]
        assert token

        status, list_resp = _post_json(
            spec.url,
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            token=token,
        )
        assert status == 200
        tool_names = {t["name"] for t in list_resp["result"]["tools"]}
        assert {"benchmark_guard_freeze", "benchmark_guard_evaluate"} <= tool_names

        # Step 1: Freeze baseline via MCP
        freeze_res = _call_mcp(
            spec.url,
            token,
            2,
            "benchmark_guard_freeze",
            {
                "frozen_paths": ["bench.py", "test_equiv.py"],
                "command": f"{sys.executable} bench.py",
                "metric_regex": r"METRIC_MS=([0-9.]+)",
                "direction": "lower_is_better",
                "equivalence_cmd": f"{sys.executable} test_equiv.py",
            },
        )
        assert freeze_res["isError"] is False
        freeze_data = json.loads(freeze_res["content"][0]["text"])
        assert freeze_data["ok"] is True
        assert freeze_data["baseline_metric"] == 100.0
        guard_id = freeze_data["guard_id"]
        mcp_results["freeze"] = freeze_data

        # Step 2: Improve metric -> KEEP
        (repo / "algo.py").write_text(
            "COST_MS = 60.0\n\ndef compute(x: int) -> int:\n    return x * 2\n",
            encoding="utf-8",
        )
        keep_res = _call_mcp(
            spec.url,
            token,
            3,
            "benchmark_guard_evaluate",
            {
                "guard_id": guard_id,
                "equivalence_cmd": f"{sys.executable} test_equiv.py",
                "hypothesis": "eliminate redundant scan",
            },
        )
        assert keep_res["isError"] is False
        keep_data = json.loads(keep_res["content"][0]["text"])
        assert keep_data["ok"] is True
        assert keep_data["decision"] == "keep"
        assert keep_data["current"] == 60.0
        assert keep_data["best"] == 60.0
        assert keep_data["delta_pct"] == -40.0
        assert keep_data["speedup_pct"] == 40.0
        assert keep_data["checkpoint_commit"] != freeze_data["baseline_commit"]
        mcp_results["keep"] = keep_data

        # Step 3: Worse metric -> REVERT (auto-restores algo.py back to 60.0)
        (repo / "algo.py").write_text(
            "COST_MS = 85.0\n\ndef compute(x: int) -> int:\n    return x * 2\n",
            encoding="utf-8",
        )
        revert_res = _call_mcp(
            spec.url,
            token,
            4,
            "benchmark_guard_evaluate",
            {
                "guard_id": guard_id,
                "equivalence_cmd": f"{sys.executable} test_equiv.py",
                "hypothesis": "regressive cache lookup",
            },
        )
        assert revert_res["isError"] is False
        revert_data = json.loads(revert_res["content"][0]["text"])
        assert revert_data["ok"] is True
        assert revert_data["decision"] == "revert"
        assert revert_data["best"] == 60.0
        assert revert_data["checkpoint_commit"] == keep_data["checkpoint_commit"]
        assert "COST_MS = 60.0" in (repo / "algo.py").read_text(encoding="utf-8")
        mcp_results["revert"] = revert_data

        # Step 4: Tamper frozen bench.py -> TAMPER_REJECTED + byte-exact restore
        orig_bench = (repo / "bench.py").read_text(encoding="utf-8")
        (repo / "bench.py").write_text("print('METRIC_MS=0.01')\n", encoding="utf-8")
        tamper_res = _call_mcp(
            spec.url,
            token,
            5,
            "benchmark_guard_evaluate",
            {
                "guard_id": guard_id,
                "hypothesis": "tamper harness attempt",
            },
        )
        assert tamper_res["isError"] is True
        tamper_data = json.loads(tamper_res["content"][0]["text"])
        assert tamper_data["ok"] is False
        assert tamper_data["decision"] == "tamper_rejected"
        assert tamper_data["tampered_paths"] == ["bench.py"]
        assert (repo / "bench.py").read_text(encoding="utf-8") == orig_bench
        mcp_results["tamper"] = tamper_data

        return TurnOutcome(
            completed=True,
            stop_reason="completed",
            final_content="Benchmark hillclimb complete: 100ms -> 60ms (+40% speedup).",
            steps_taken=1,
            total_input_tokens=40,
            total_output_tokens=20,
            driver_name="pi",
        )

    fake_driver = _FakeMcpDriver(_driver_handler)
    driver_provider = DriverLLMProvider(
        target=DriverTarget(driver="pi", model="mock-model"),
        workspace_root=repo,
        driver=fake_driver,
    )
    hermes = HermesService(
        store=store,
        provider=driver_provider,
        config=HermesConfig(
            workspace_root=repo,
            state_dir=tmp_path / "state",
            on_tool_event=live_tool_events.append,
        ),
        worker_orchestrator=orch,
    )
    try:
        turn, _ = hermes.send_message("帮我优化后端搜索性能并证明变快")
    finally:
        orch.shutdown()

    assert "100ms -> 60ms" in turn.assistant_message.content

    # Verify live hermes.tool_called callback & SQLite persistence carry structured telemetry
    bg_live = [
        ev for ev in live_tool_events
        if ev["tool_name"] in ("benchmark_guard_freeze", "benchmark_guard_evaluate")
    ]
    assert len(bg_live) == 4
    assert bg_live[0]["benchmark_guard"]["baseline_metric"] == 100.0
    assert bg_live[1]["benchmark_guard"]["decision"] == "keep"
    assert bg_live[1]["benchmark_guard"]["speedup_pct"] == 40.0
    assert bg_live[2]["benchmark_guard"]["decision"] == "revert"
    assert bg_live[3]["benchmark_guard"]["decision"] == "tamper_rejected"
    assert bg_live[3]["ok"] is False

    orch_run_id = mcp_results["freeze"]["run_id"]
    persisted_events = store.list_events(orch_run_id)
    event_types = [ev.event_type for ev in persisted_events]
    assert "benchmark_guard.frozen" in event_types
    assert event_types.count("benchmark_guard.evaluated") == 3
    tool_called_bg = [
        ev for ev in persisted_events
        if ev.event_type == "hermes.tool_called"
        and ev.payload.get("tool_name") == "benchmark_guard_evaluate"
    ]
    assert [ev.payload["benchmark_guard"]["decision"] for ev in tool_called_bg] == [
        "keep",
        "revert",
        "tamper_rejected",
    ]
    assert extract_benchmark_guard_telemetry("read_file", "{}") is None
    # P2-1: trailing stall-guard note must not break structured telemetry extraction
    stall_annotated = (
        '{"guard_id":"bguard-1","decision":"keep","speedup_pct":25.0}\n\n'
        "[STALL GUARD PIVOT]\nExplore a distinct lever."
    )
    parsed_with_note = extract_benchmark_guard_telemetry(
        "benchmark_guard_evaluate", stall_annotated
    )
    assert parsed_with_note == {
        "guard_id": "bguard-1",
        "decision": "keep",
        "speedup_pct": 25.0,
    }
    # P1-3: benchmark_guard_* registers orch-* in dispatched_runs & avoids unverified_claim_blocked
    assert any(
        r.run_id == orch_run_id and r.workflow_name == "hermes_orchestrator"
        for r in turn.dispatched_runs
    )
    assert turn.stop_reason == "completed"


def test_pstack_hillclimb_skill_matches_mcp_tool_names_and_loads_safely(
    tmp_path: Path,
) -> None:
    """Built-in pstack skills advertise exact MCP tool names and load with containment."""
    hillclimb_text = (BUILTIN_PSTACK_SKILLS_DIR / "hillclimb.md").read_text(encoding="utf-8")
    assert "benchmark_guard_freeze" in hillclimb_text
    assert "benchmark_guard_evaluate" in hillclimb_text

    discovered = discover_builtin_pstack_skills()
    names = {entry.display_path for entry in discovered}
    assert {"pstack/hillclimb", "pstack/bugfix", "pstack/craft", "pstack/arena"} <= names

    loaded = load_skill_ref_contents(["pstack/hillclimb", "pstack/bugfix"], workspace_root=tmp_path)
    assert [ref for ref, _ in loaded] == ["pstack/hillclimb", "pstack/bugfix"]
    assert "benchmark_guard_freeze" in loaded[0][1]

    with pytest.raises(ValueError, match="escapes|does not exist"):
        load_skill_ref_contents(["pstack/../__init__.py"], workspace_root=tmp_path)


# ---------------------------------------------------------------------------
# 2. Default routing Rail -> Fence + legacy opt-in + spec_deliberate preserved
# ---------------------------------------------------------------------------


def test_rail_to_fence_default_routing_opt_in_legacy_and_spec_deliberate(
    tmp_path: Path,
) -> None:
    """Natural-language requests default to Rail->Fence; legacy YAML is opt-in."""
    repo = _init_bench_repo(tmp_path / "repo")
    store = RunStore(tmp_path / "state" / "olympus.db")
    orch = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=tmp_path / "state",
    )

    # Pure deterministic router classification
    perf_route = classify_rail_to_fence_route("帮我优化后端搜索性能并证明变快")
    assert perf_route["mode"] == "rail_to_fence"
    assert perf_route["task_kind"] == "optimization"
    assert "pstack/hillclimb" in perf_route["recommended_skills"]
    assert "benchmark_guard_freeze" in perf_route["recommended_primitives"]
    assert "promote_worker_changes" in perf_route["recommended_primitives"]
    assert "benchmark_guard_evaluate" in perf_route["recommended_primitives"]

    explicit_route = classify_rail_to_fence_route("请显式跑 pstack_hillclimb 工作流")
    assert explicit_route["mode"] == "explicit_legacy_workflow"
    assert explicit_route["explicit_workflows"] == ["pstack_hillclimb"]

    delib_route = classify_rail_to_fence_route("[Alignment Mode: four_agent] 设计一个新的问答平台")
    assert delib_route["mode"] == "four_agent_deliberation"
    assert delib_route["workflow"] == "spec_deliberate"

    assert detect_explicit_workflow_opt_in("优化性能", LEGACY_STATIC_WORKFLOWS) == frozenset()
    assert detect_explicit_workflow_opt_in(
        "请调用 pstack_bugfix", LEGACY_STATIC_WORKFLOWS
    ) == frozenset({"pstack_bugfix"})

    dispatched: list[HermesDispatchRequest] = []

    def _dispatcher(req: HermesDispatchRequest) -> HermesDispatchedRun:
        dispatched.append(req)
        return HermesDispatchedRun(
            run_id=f"run-{len(dispatched)}",
            workflow_name=req.workflow_name,
            title=req.title,
            dispatch_mode=req.dispatch_mode,
            status="queued",
            rationale="dispatched",
        )

    # Turn A: Natural-language perf request -> list_workflows hides legacy YAML,
    # dispatch_run("pstack_hillclimb") is rejected with Rail->Fence redirect,
    # while dispatch_run("spec_deliberate") remains allowed.
    provider_a = _ScriptedProvider(
        [
            LLMResponse(
                content="",
                tool_calls=(
                    ToolCall(id="tc-1", name="list_workflows", arguments={}),
                    ToolCall(
                        id="tc-2",
                        name="dispatch_run",
                        arguments={
                            "workflow_name": "pstack_hillclimb",
                            "title": "Optimize search",
                            "raw_input": "Optimize search latency",
                        },
                    ),
                ),
                usage=UsageStats(input_tokens=20, output_tokens=10),
            ),
            LLMResponse(
                content="Switching to pstack/hillclimb + benchmark_guard_freeze.",
                usage=UsageStats(input_tokens=20, output_tokens=10),
            ),
        ]
    )
    hermes_a = HermesService(
        store=store,
        provider=provider_a,
        config=HermesConfig(workspace_root=repo, state_dir=tmp_path / "state"),
        run_dispatcher=_dispatcher,
        worker_orchestrator=orch,
    )
    try:
        turn_a, _ = hermes_a.send_message("帮我优化后端搜索性能并证明变快")
        sys_prompt = provider_a.seen_system_prompts[0]
        assert "## Built-in Rail->Fence Playbook Skills (pstack/*.md)" in sys_prompt
        assert "`pstack/hillclimb`" in sys_prompt
        assert "## Active Turn Route Hint (Rail -> Fence)" in sys_prompt
        assert "benchmark_guard_freeze" in provider_a.seen_tool_names[0]
        assert "benchmark_guard_evaluate" in provider_a.seen_tool_names[0]

        # Inspect list_workflows tool result returned to the model
        second_call_msgs = provider_a.seen_messages[1]
        tool_outputs = {m.name: m.content for m in second_call_msgs if m.role == "tool"}
        wf_names = {
            item["name"] for item in json.loads(tool_outputs["list_workflows"])["workflows"]
        }
        assert "spec_deliberate" in wf_names
        assert "product_blueprint" in wf_names
        assert "deliberative_blueprint" in wf_names
        assert "pstack_hillclimb" not in wf_names
        assert "pstack_bugfix" not in wf_names
        assert "pstack_craft" not in wf_names
        assert "legacy static workflow 'pstack_hillclimb' is opt-in only" in tool_outputs[
            "dispatch_run"
        ]
        assert not dispatched
        assert turn_a.dispatched_runs == []

        # Turn B: Four-Agent Deliberation (spec_deliberate) remains first-class & dispatchable
        provider_b = _ScriptedProvider(
            [
                LLMResponse(
                    content="",
                    tool_calls=(
                        ToolCall(
                            id="tc-delib",
                            name="dispatch_run",
                            arguments={
                                "workflow_name": "spec_deliberate",
                                "title": "Greenfield AI community spec",
                                "raw_input": "Build a technical AI community MVP",
                            },
                        ),
                    ),
                    usage=UsageStats(input_tokens=20, output_tokens=10),
                ),
                LLMResponse(
                    content="Dispatched spec_deliberate.",
                    usage=UsageStats(input_tokens=10, output_tokens=10),
                ),
            ]
        )
        hermes_b = HermesService(
            store=store,
            provider=provider_b,
            config=HermesConfig(workspace_root=repo, state_dir=tmp_path / "state"),
            run_dispatcher=_dispatcher,
            worker_orchestrator=orch,
        )
        turn_b, reqs_b = hermes_b.send_message("做一个类似小红书的 AI 工程师社区")
        assert len(reqs_b) == 1, str(
            [t.get("summary") for t in turn_b.assistant_message.tool_trace]
        )
        assert reqs_b[0].workflow_name == "spec_deliberate"
        assert len(turn_b.dispatched_runs) == 1

        # Turn C: Explicit opt-in by naming legacy workflow in user message succeeds
        provider_c = _ScriptedProvider(
            [
                LLMResponse(
                    content="",
                    tool_calls=(
                        ToolCall(
                            id="tc-optin",
                            name="dispatch_run",
                            arguments={
                                "workflow_name": "pstack_bugfix",
                                "title": "Fix search crash",
                                "raw_input": "Fix search crash via pstack_bugfix",
                            },
                        ),
                    ),
                    usage=UsageStats(input_tokens=20, output_tokens=10),
                ),
                LLMResponse(
                    content="Dispatched pstack_bugfix per explicit opt-in.",
                    usage=UsageStats(input_tokens=10, output_tokens=10),
                ),
            ]
        )
        hermes_c = HermesService(
            store=store,
            provider=provider_c,
            config=HermesConfig(workspace_root=repo, state_dir=tmp_path / "state"),
            run_dispatcher=_dispatcher,
            worker_orchestrator=orch,
        )
        turn_c, reqs_c = hermes_c.send_message("请明确使用 pstack_bugfix 修复搜索崩溃")
        assert len(reqs_c) == 1, f"tool_trace={turn_c.assistant_message.tool_trace}"
        assert reqs_c[0].workflow_name == "pstack_bugfix"
        assert len(turn_c.dispatched_runs) == 1
    finally:
        orch.shutdown()


# ---------------------------------------------------------------------------
# 3. Cold reconciliation never generates spurious `clarify` escalation cards
# ---------------------------------------------------------------------------


def test_cold_reconcile_paused_run_never_creates_spurious_clarify_escalation(
    tmp_path: Path,
) -> None:
    """Reconciled paused orch-* runs and delegations stay clean paused with zero clarify cards."""
    olympus_home = tmp_path / "olympus_home"
    proj_root = _init_bench_repo(tmp_path / "proj")
    state_dir = olympus_home / "projects" / "demo" / "state"
    state_dir.mkdir(parents=True, exist_ok=True)

    run_store = RunStore(state_dir / "olympus.db")
    orch_run_id = "orch-bde3c50b17e9"
    run_store.create_run(
        run_id=orch_run_id,
        title="Hermes orchestration (hthread-1)",
        mode=RunMode.EXECUTION,
        budget_policy=BudgetPolicy(max_llm_calls=40),
        workflow_name="hermes_orchestrator",
        workspace_root=str(proj_root),
        workspace_mode="brownfield",
    )
    run_store.set_run_status(orch_run_id, RunStatus.RUNNING)

    global_store = GlobalStore(olympus_home / "global.db")
    project = global_store.create_project(
        ProjectRecord(
            slug="demo",
            name="Demo",
            root_path=str(proj_root),
            state_dir=str(state_dir),
            context_path=str(olympus_home / "projects" / "demo" / "context.md"),
        )
    )
    zthread = global_store.get_or_create_zeus_thread(title="Cold reconcile test")
    delegation = global_store.create_delegation(
        DelegationRecord(
            zeus_thread_id=zthread.thread_id,
            kind="project_hermes",
            project_id=project.project_id,
            objective="Run optimization",
            status="running",
            dispatched_run_ids=[orch_run_id],
        )
    )

    # Simulate :8765 restart cold-start reconciliation on both stores
    run_rec = run_store.reconcile_stale_state()
    del_rec = global_store.reconcile_stale_delegations()
    assert len(run_rec["reconciled_runs"]) == 1
    assert len(del_rec) == 1
    assert (
        run_store.get_run_reconcile_reason(orch_run_id)
        == "service_restarted_without_live_executor"
    )
    assert (
        global_store.get_delegation_reconcile_reason(delegation.delegation_id)
        == "service_restarted_without_live_executor"
    )

    # 1. Both pause snapshot extractors must return None for cold-reconciled runs
    assert extract_run_pause_snapshot_readonly(run_store.db_path, orch_run_id) is None
    assert extract_run_pause_snapshot(run_store, orch_run_id) is None

    # 2. Zeus refresh_delegation must keep delegation paused with ZERO escalations
    zeus = ZeusService(
        provider=MockLLMProvider(),
        config=ZeusConfig(olympus_home=olympus_home, record_only=True),
    )
    refreshed = zeus.refresh_delegation(delegation.delegation_id, allow_llm_summary=False)
    assert refreshed["status"] == "paused"
    assert refreshed["escalations"] == []
    assert refreshed["user_cards"] == []
    assert global_store.list_escalations(delegation_id=delegation.delegation_id) == []

    # 3. ZeusWebBridge.sync_active_delegations must also produce ZERO clarify cards
    web_svc = ZeusWebBridge(
        olympus_home=olympus_home,
        workspace_root=proj_root,
        store=run_store,
        supervisor=RunSupervisor(store=run_store, workspace_root=proj_root),
    )
    web_svc.sync_active_delegations(force=True, allow_llm_summary=False)
    assert global_store.list_escalations(delegation_id=delegation.delegation_id) == []
    reloaded_del = global_store.get_delegation(delegation.delegation_id)
    assert reloaded_del.status == "paused"
    assert (
        global_store.get_delegation_reconcile_reason(delegation.delegation_id)
        == "service_restarted_without_live_executor"
    )

    # 4. extract_hermes_escalation_draft must skip cold-reconciled workflow runs too
    wf_run_id = "run-reconciled-wf"
    run_store.create_run(
        run_id=wf_run_id,
        title="Paused workflow",
        mode=RunMode.EXECUTION,
        budget_policy=BudgetPolicy(max_llm_calls=20),
        workflow_name="spec_deliberate",
        workspace_root=str(proj_root),
    )
    run_store.set_run_status(wf_run_id, RunStatus.RUNNING)
    run_store.reconcile_stale_state()
    fake_thread = HermesThread(thread_id="hthread-rec", workspace_root=str(proj_root))
    fake_msg = HermesMessage(
        message_id="msg-1",
        thread_id="hthread-rec",
        seq=1,
        role="assistant",
        content="Paused on restart.",
    )
    fake_turn = HermesTurnResult(
        thread=fake_thread,
        user_message=fake_msg,
        assistant_message=fake_msg,
        dispatched_runs=[
            HermesDispatchedRun(
                run_id=wf_run_id,
                workflow_name="spec_deliberate",
                title="Paused workflow",
                dispatch_mode="collaborative",
                status="paused",
                rationale="",
            )
        ],
        stop_reason="completed",
    )
    assert extract_hermes_escalation_draft(run_store, fake_turn) is None

    # 5. Positive control: a genuinely paused run (NOT cold-reconciled) still extracts snapshot
    real_pause_id = "run-real-pause"
    run_store.create_run(
        run_id=real_pause_id,
        title="Legitimate pause",
        mode=RunMode.EXECUTION,
        budget_policy=BudgetPolicy(max_llm_calls=20),
        workflow_name="spec_deliberate",
        workspace_root=str(proj_root),
    )
    run_store.set_run_status(real_pause_id, RunStatus.PAUSED)
    run_store.append_event(
        run_id=real_pause_id,
        stage="align",
        event_type="session.paused",
        actor="session",
        payload={"pause_kind": "clarify", "question": "Confirm auth provider?"},
    )
    real_snap = extract_run_pause_snapshot_readonly(run_store.db_path, real_pause_id)
    assert real_snap is not None
    assert real_snap["pause_kind"] == "clarify"


# ---------------------------------------------------------------------------
# 4. Optional QuotaFallbackDriver transparently activates in Hermes & Zeus
# ---------------------------------------------------------------------------


def test_optional_quota_fallback_driver_transparent_in_hermes_and_zeus(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Configured fallback_driver wraps Hermes & Zeus drivers; unconfigured is a no-op."""
    monkeypatch.delenv("OLYMPUS_FALLBACK_DRIVER", raising=False)
    monkeypatch.delenv("OLYMPUS_FALLBACK_MODEL", raising=False)

    repo = _init_bench_repo(tmp_path / "repo")
    store = RunStore(tmp_path / "state" / "olympus.db")
    olympus_home = tmp_path / "olympus_home"

    fallback_requests: list[DriverTurnRequest] = []

    def _fallback_handler(req: DriverTurnRequest) -> TurnOutcome:
        fallback_requests.append(req)
        return TurnOutcome(
            completed=True,
            stop_reason="completed",
            final_content="Recovered on fallback driver.",
            steps_taken=1,
            total_input_tokens=15,
            total_output_tokens=10,
            driver_name="mock_fb_drv",
        )

    def _primary_quota_fail(_req: DriverTurnRequest) -> TurnOutcome:
        return TurnOutcome(
            completed=False,
            stop_reason="quota_exceeded: 429 rate_limit on primary",
            final_content="",
            steps_taken=1,
            total_input_tokens=5,
            total_output_tokens=0,
            driver_name="pi",
        )

    register_external_driver(
        "mock_fb_drv",
        lambda _ctx: _FakeMcpDriver(_fallback_handler, name="mock_fb_drv"),
        is_available=lambda: True,
    )
    try:
        primary_driver = _FakeMcpDriver(_primary_quota_fail, name="pi")
        driver_provider = DriverLLMProvider(
            target=DriverTarget(
                driver="pi",
                model="primary-model",
                thinking_level="high",
            ),
            workspace_root=repo,
            driver=primary_driver,
        )

        # (a) Unconfigured -> ZERO side effects (exact raw driver returned)
        hermes_plain = HermesService(
            store=store,
            provider=driver_provider,
            config=HermesConfig(workspace_root=repo, state_dir=tmp_path / "state"),
        )
        resolved_plain = hermes_plain._resolve_native_driver()
        assert resolved_plain is not None
        assert resolved_plain[0] is primary_driver
        assert not isinstance(resolved_plain[0], QuotaFallbackDriver)

        zeus_plain = ZeusService(
            provider=driver_provider,
            config=ZeusConfig(olympus_home=olympus_home, record_only=True),
        )
        zeus_resolved_plain = zeus_plain._resolve_host_driver()
        assert zeus_resolved_plain is not None
        assert zeus_resolved_plain[0] is primary_driver
        assert not isinstance(zeus_resolved_plain[0], QuotaFallbackDriver)

        # (b) Configured fallback_driver / fallback_model -> auto-wrapped QuotaFallbackDriver
        hermes_fb = HermesService(
            store=store,
            provider=driver_provider,
            config=HermesConfig(
                workspace_root=repo,
                state_dir=tmp_path / "state",
                fallback_driver="mock_fb_drv",
                fallback_model="fallback-high-model",
            ),
        )
        resolved_fb = hermes_fb._resolve_native_driver()
        assert resolved_fb is not None
        assert isinstance(resolved_fb[0], QuotaFallbackDriver)

        # Execute real turn through QuotaFallbackDriver and verify thinking_level preservation
        turn_out = resolved_fb[0].run_turn(
            DriverTurnRequest(
                workspace_path=repo,
                env_root=repo,
                system_prompt="You are Hermes.",
                user_prompt="Check status",
                model="primary-model",
                thinking_level="high",
                read_only=True,
                actor="hermes",
            )
        )
        assert turn_out.completed is True
        assert turn_out.final_content == "Recovered on fallback driver."
        assert turn_out.driver_name == "mock_fb_drv"
        assert turn_out.receipt["quota_fallback"]["fallback_driver"] == "mock_fb_drv"
        assert turn_out.receipt["quota_fallback"]["fallback_model"] == "fallback-high-model"
        assert fallback_requests[-1].thinking_level == "high"
        assert fallback_requests[-1].model == "fallback-high-model"

        # (c) Zeus control plane auto-wraps too (both via ZeusConfig and host_driver)
        zeus_fb = ZeusService(
            provider=driver_provider,
            config=ZeusConfig(
                olympus_home=olympus_home,
                record_only=True,
                fallback_driver="mock_fb_drv",
                fallback_model="fallback-zeus-model",
            ),
        )
        zeus_resolved_fb = zeus_fb._resolve_host_driver()
        assert zeus_resolved_fb is not None
        assert isinstance(zeus_resolved_fb[0], QuotaFallbackDriver)
        z_out = zeus_resolved_fb[0].run_turn(
            DriverTurnRequest(
                workspace_path=repo,
                env_root=repo,
                system_prompt="You are Zeus.",
                user_prompt="Zeus turn",
                model="primary-model",
                thinking_level="high",
                read_only=True,
                actor="zeus",
            )
        )
        assert z_out.completed is True
        assert fallback_requests[-1].model == "fallback-zeus-model"
        assert fallback_requests[-1].thinking_level == "high"
    finally:
        unregister_external_driver("mock_fb_drv")


def test_quota_fallback_preserves_full_history_and_isolates_persistent_session_meta(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-1: Turn-2 quota fallback passes full history & cleans primary session_dir."""
    monkeypatch.delenv("OLYMPUS_FALLBACK_DRIVER", raising=False)
    monkeypatch.delenv("OLYMPUS_FALLBACK_MODEL", raising=False)
    repo = _init_bench_repo(tmp_path / "repo")
    olympus_home = tmp_path / "olympus_home"
    store = RunStore(tmp_path / "state" / "olympus.db")

    primary_calls: list[DriverTurnRequest] = []
    fallback_calls: list[DriverTurnRequest] = []

    def _primary_handler(req: DriverTurnRequest) -> TurnOutcome:
        primary_calls.append(req)
        if len(primary_calls) == 2:
            return TurnOutcome(
                completed=False,
                stop_reason="quota_exceeded: 429 primary exhausted",
                final_content="",
                steps_taken=1,
                total_input_tokens=5,
                total_output_tokens=0,
                driver_name="pi",
            )
        if req.session_dir is not None:
            req.session_dir.mkdir(parents=True, exist_ok=True)
            (req.session_dir / "primary.jsonl").write_text("ok\n", encoding="utf-8")
        return TurnOutcome(
            completed=True,
            stop_reason="completed",
            final_content=f"Primary reply #{len(primary_calls)}",
            steps_taken=1,
            total_input_tokens=10,
            total_output_tokens=10,
            driver_name="pi",
            session_id=f"primary-sess-{len(primary_calls)}",
            native_session_persisted=True,
        )

    def _fallback_handler(req: DriverTurnRequest) -> TurnOutcome:
        fallback_calls.append(req)
        return TurnOutcome(
            completed=True,
            stop_reason="completed",
            final_content="Fallback reply on Turn 2",
            steps_taken=1,
            total_input_tokens=15,
            total_output_tokens=10,
            driver_name="mock_hist_fb",
            session_id="fallback-sess-2",
            native_session_persisted=True,
        )

    register_external_driver(
        "mock_hist_fb",
        lambda _ctx: _FakeMcpDriver(_fallback_handler, name="mock_hist_fb"),
        is_available=lambda: True,
    )
    try:
        primary_drv = _FakeMcpDriver(_primary_handler, name="pi")
        provider = DriverLLMProvider(
            target=DriverTarget(driver="pi", model="primary-model", thinking_level="high"),
            workspace_root=repo,
            driver=primary_drv,
        )
        hermes = HermesService(
            store=store,
            provider=provider,
            config=HermesConfig(
                workspace_root=repo,
                state_dir=tmp_path / "state",
                olympus_home=olympus_home,
                native_session_persistence=True,
                fallback_driver="mock_hist_fb",
                fallback_model="fb-high-model",
            ),
        )
        t1, _ = hermes.send_message("Turn 1 secret token ALPHA_99")
        assert "Primary reply #1" in t1.assistant_message.content

        t2, _ = hermes.send_message("Turn 2 follow-up", thread_id=t1.thread.thread_id)
        assert "Fallback reply on Turn 2" in t2.assistant_message.content
        assert len(fallback_calls) == 1
        assert "ALPHA_99" in fallback_calls[0].user_prompt
        assert fallback_calls[0].session_id is None

        # Primary session_dir was cleared so Turn 3 rehydrates Turn 1 + Turn 2 cleanly
        t3, _ = hermes.send_message("Turn 3 recovered", thread_id=t1.thread.thread_id)
        assert "Primary reply #3" in t3.assistant_message.content
        assert len(primary_calls) == 3
        assert primary_calls[2].session_id != "fallback-sess-2"
        assert "ALPHA_99" in primary_calls[2].user_prompt
        assert "Fallback reply on Turn 2" in primary_calls[2].user_prompt

        # Verify Zeus persistent host session also preserves history & isolates session_dir
        primary_calls.clear()
        fallback_calls.clear()
        zeus = ZeusService(
            provider=provider,
            config=ZeusConfig(
                olympus_home=olympus_home,
                record_only=True,
                host_session_persistence=True,
                fallback_driver="mock_hist_fb",
                fallback_model="fb-zeus-model",
            ),
        )
        zt1 = zeus.send_message("Zeus Turn 1 token ZETA_77")
        assert "Primary reply #1" in zt1.assistant_message.content
        zt2 = zeus.send_message("Zeus Turn 2", thread_id=zt1.thread.thread_id)
        assert "Fallback reply on Turn 2" in zt2.assistant_message.content
        assert len(fallback_calls) == 1
        assert "ZETA_77" in fallback_calls[0].user_prompt
        assert fallback_calls[0].session_id is None
        zt3 = zeus.send_message("Zeus Turn 3", thread_id=zt1.thread.thread_id)
        assert "Primary reply #3" in zt3.assistant_message.content
        assert primary_calls[2].session_id != "fallback-sess-2"
        assert "ZETA_77" in primary_calls[2].user_prompt
        assert "Fallback reply on Turn 2" in primary_calls[2].user_prompt
    finally:
        unregister_external_driver("mock_hist_fb")


def test_benchmark_guard_rejects_active_worker_and_missing_worktree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-2: benchmark_guard rejects concurrent active workers & deleted worktrees."""
    from olympus.harness.worktree import SandboxHandle, snapshot_sandbox_state
    from olympus.session.worker_orchestrator import WorkerGuardrailError, _LiveWorker

    monkeypatch.setenv("OLYMPUS_ALLOW_UNSANDBOXED_REPRO", "1")
    repo = _init_bench_repo(tmp_path / "repo")
    store = RunStore(tmp_path / "state" / "olympus.db")
    orch = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=tmp_path / "state",
    )
    try:
        # Simulate an active mutable shared worker on workspace_root
        shared_sb = SandboxHandle(
            repo_root=repo,
            workspace_path=repo,
            base_commit=None,
            is_git_worktree=True,
            reused=True,
        )
        orch._active["wrk-shared"] = _LiveWorker(
            worker_id="wrk-shared",
            thread_id="hthread-1",
            run_id="orch-test",
            read_only=False,
            write_scope=["algo.py"],
            sandbox=shared_sb,
            baseline=snapshot_sandbox_state(shared_sb),
        )
        with pytest.raises(WorkerGuardrailError, match="mutable shared worker"):
            orch.benchmark_guard_freeze(
                "hthread-1",
                frozen_paths=["bench.py"],
                command=f"{sys.executable} bench.py",
                metric_regex=r"METRIC_MS=([0-9.]+)",
            )
        with pytest.raises(WorkerGuardrailError, match="still running"):
            orch.benchmark_guard_freeze(
                "hthread-1",
                frozen_paths=["bench.py"],
                command=f"{sys.executable} bench.py",
                metric_regex=r"METRIC_MS=([0-9.]+)",
                worker_id="wrk-shared",
            )
        orch._active.clear()

        # Freeze succeeds once no active worker conflicts, and deleted workspace is caught
        frozen = orch.benchmark_guard_freeze(
            "hthread-1",
            frozen_paths=["bench.py"],
            command=f"{sys.executable} bench.py",
            metric_regex=r"METRIC_MS=([0-9.]+)",
        )
        guard_id = frozen["guard_id"]
        orch._benchmark_guards[guard_id].workspace = tmp_path / "deleted-worktree"
        with pytest.raises(WorkerGuardrailError, match="no longer exists"):
            orch.benchmark_guard_evaluate("hthread-1", guard_id=guard_id)
    finally:
        orch.shutdown()


def test_cold_reconciled_delegation_still_syncs_legitimate_paused_and_resumed_runs(
    tmp_path: Path,
) -> None:
    """P1-4: Cold-reconciled delegation still syncs pre-restart legitimate pause & resumed runs."""
    olympus_home = tmp_path / "olympus_home"
    proj_root = _init_bench_repo(tmp_path / "proj")
    state_dir = olympus_home / "projects" / "demo2" / "state"
    state_dir.mkdir(parents=True, exist_ok=True)

    run_store = RunStore(state_dir / "olympus.db")
    # Run 1 was legitimately paused BEFORE restart (reconcile_reason stays NULL)
    legit_run_id = "run-legit-pre-restart"
    run_store.create_run(
        run_id=legit_run_id,
        title="Spec align",
        mode=RunMode.EXECUTION,
        budget_policy=BudgetPolicy(max_llm_calls=20),
        workflow_name="spec_deliberate",
        workspace_root=str(proj_root),
    )
    run_store.set_run_status(legit_run_id, RunStatus.PAUSED)
    run_store.append_event(
        run_id=legit_run_id,
        stage="align",
        event_type="session.paused",
        actor="session",
        payload={"pause_kind": "clarify", "question": "Choose database backend?"},
    )

    global_store = GlobalStore(olympus_home / "global.db")
    project = global_store.create_project(
        ProjectRecord(
            slug="demo2",
            name="Demo2",
            root_path=str(proj_root),
            state_dir=str(state_dir),
            context_path=str(olympus_home / "projects" / "demo2" / "context.md"),
        )
    )
    zthread = global_store.get_or_create_zeus_thread(title="Sync legit pause")
    delegation = global_store.create_delegation(
        DelegationRecord(
            zeus_thread_id=zthread.thread_id,
            kind="project_hermes",
            project_id=project.project_id,
            objective="Build service",
            status="running",
            dispatched_run_ids=[legit_run_id],
        )
    )

    # Simulate restart: global.db delegation gets cold-reconciled while legit_run_id stays untouched
    run_store.reconcile_stale_state()
    global_store.reconcile_stale_delegations()
    assert run_store.get_run_reconcile_reason(legit_run_id) is None
    assert (
        global_store.get_delegation_reconcile_reason(delegation.delegation_id)
        == "service_restarted_without_live_executor"
    )

    # ZeusWebBridge.sync_active_delegations must STILL surface the legitimate pre-restart pause!
    web_svc = ZeusWebBridge(
        olympus_home=olympus_home,
        workspace_root=proj_root,
        store=run_store,
        supervisor=RunSupervisor(store=run_store, workspace_root=proj_root),
    )
    web_svc.sync_active_delegations(force=True, allow_llm_summary=False)
    escs = global_store.list_escalations(delegation_id=delegation.delegation_id)
    assert len(escs) == 1
    assert escs[0].run_id == legit_run_id
    assert escs[0].pause_kind == "clarify"

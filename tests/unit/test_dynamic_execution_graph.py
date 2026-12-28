"""Unit tests for v0.4.0 Wave 3B-UI dynamic_execution_graph projection."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from olympus.core.contracts import (
    BudgetPolicy,
    RunMode,
    RunStatus,
    WorkerRecord,
)
from olympus.core.store import RunStore
from olympus.core.verification_contracts import (
    VERIFICATION_EVENT_EXTRA_ROUND_UNLOCKED,
    VERIFICATION_EVENT_ROUND_COMPLETED,
    VERIFICATION_EVENT_ROUND_STARTED,
    VERIFICATION_EVENT_STOP_LOSS_ESCALATED,
)
from olympus.web.projection import build_run_projection
from olympus.web.schemas import RunProjection


def test_dynamic_execution_graph_grows_roles_tokens_and_round3_pass(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "runs.db")
    run_id = "orch-wave3b-pass"
    store.create_run(
        run_id=run_id,
        title="Build invoice dashboard",
        mode=RunMode.EXECUTION,
        workflow_name="hermes_orchestrator",
        workspace_root=str(tmp_path),
        budget_policy=BudgetPolicy(max_llm_calls=40),
    )
    store.set_run_status(run_id, RunStatus.RUNNING, actor="zeus", stage="orchestrate")
    base = datetime(2026, 12, 27, 12, 0, 0, tzinfo=UTC)

    store.append_event(
        run_id=run_id,
        stage="orchestrate",
        event_type="graph.input_recorded",
        actor="zeus",
        payload={"raw_input": "Build invoice dashboard with CSV export"},
    )
    store.append_event(
        run_id=run_id,
        stage="orchestrate",
        event_type="hermes.tool_called",
        actor="hermes",
        payload={
            "tool_name": "spawn_worker",
            "ok": True,
            "duration_ms": 180,
            "summary": "Spawn builder for CSV export sk-ant-secret123456789012345678",
        },
    )
    store.create_hermes_worker(
        WorkerRecord(
            worker_id="wrk-builder-1",
            run_id=run_id,
            thread_id="hth-1",
            delegation_id="del-1",
            title="Implement invoice API & CSV export",
            worker_role="builder",
            status="completed",
            driver_name="pi",
            model="gemini-4-neon",
            steps_taken=6,
            input_tokens=1200,
            output_tokens=450,
            final_summary="Implemented /api/invoices and CSV exporter",
            last_action="write_file · src/invoices.py",
            changed_files=["src/invoices.py", "tests/test_invoices.py"],
            created_at=base,
            updated_at=base + timedelta(seconds=18),
            finished_at=base + timedelta(seconds=18),
            last_activity_at=base + timedelta(seconds=18),
        )
    )
    store.create_hermes_worker(
        WorkerRecord(
            worker_id="wrk-verifier-3",
            run_id=run_id,
            thread_id="hth-1",
            delegation_id="del-1",
            title="Argus independent browser check",
            worker_role="verifier",
            status="completed",
            driver_name="pi",
            model="gemini-4-carbon",
            steps_taken=4,
            input_tokens=800,
            output_tokens=200,
            final_summary="Round 3 passed all 4 acceptance criteria",
            created_at=base + timedelta(seconds=20),
            updated_at=base + timedelta(seconds=32),
            finished_at=base + timedelta(seconds=32),
            last_activity_at=base + timedelta(seconds=32),
        )
    )
    # Record settled budget across roles
    store.record_external_llm_usage(
        run_id,
        actor="hermes",
        purpose="orchestrate",
        input_tokens=500,
        output_tokens=200,
    )
    store.record_external_llm_usage(
        run_id,
        actor="hermes_worker:builder:wrk-builder-1",
        purpose="build",
        input_tokens=1200,
        output_tokens=450,
    )
    store.record_external_llm_usage(
        run_id,
        actor="argus",
        purpose="verify",
        input_tokens=800,
        output_tokens=200,
    )

    for rnd, verdict, blocking in [(1, "fail", 2), (2, "partial", 1), (3, "pass", 0)]:
        store.append_event(
            run_id=run_id,
            stage="verify",
            event_type=VERIFICATION_EVENT_ROUND_STARTED,
            actor="argus",
            payload={"round": rnd, "max_rounds": 3, "isolation_level": "os_bwrap"},
        )
        store.append_event(
            run_id=run_id,
            stage="verify",
            event_type=VERIFICATION_EVENT_ROUND_COMPLETED,
            actor="argus",
            payload={
                "round": rnd,
                "max_rounds": 3,
                "verdict": verdict,
                "blocking_count": blocking,
                "advisory_count": 0,
                "unverified_count": 0,
                "acceptance_passed": 4 - blocking,
                "acceptance_total": 4,
                "duration_ms": 2500 * rnd,
            },
        )

    raw_proj = build_run_projection(store, tmp_path, run_id)
    validated = RunProjection.model_validate(raw_proj)
    graph = validated.dynamic_execution_graph
    assert graph is not None
    assert graph.mode == "dynamic_hermes"
    assert graph.latest_verdict == "pass"
    assert graph.latest_round == 3
    assert graph.stop_loss_triggered is False

    node_ids = [n.node_id for n in graph.nodes]
    assert "zeus" in node_ids
    assert "hermes" in node_ids
    assert "worker:wrk-builder-1" in node_ids
    assert [n.node_id for n in graph.nodes if n.kind == "argus"] == [
        "argus:round-1",
        "argus:round-2",
        "argus:round-3",
    ]

    # Secret scrubbed on hermes action
    hermes_node = next(n for n in graph.nodes if n.node_id == "hermes")
    assert all("sk-ant-secret" not in a.detail for a in hermes_node.actions)

    # Role breakdown reconciles with budget without double-counting and with zero unclassified
    role_ids = {r.role_id for r in graph.role_breakdown}
    assert {"hermes", "hephaestus", "argus"}.issubset(role_ids)
    assert graph.total_tokens == validated.budget.total_tokens
    assert validated.budget.total_tokens == (500 + 200) + (1200 + 450) + (800 + 200)

    # Round 3 PASS ensures verify stage is done, not stuck on pending
    verify_stage = next(s for s in validated.stage_pipeline if s.id == "verify")
    assert verify_stage.status == "done"


def test_dynamic_execution_graph_stop_loss_adds_escalate_edge_and_static_run_returns_none(
    tmp_path: Path,
) -> None:
    store = RunStore(tmp_path / "runs.db")
    # Static YAML run returns dynamic_execution_graph = None
    store.create_run(
        run_id="run-static-1",
        title="Static blueprint",
        mode=RunMode.EXECUTION,
        workflow_name="product_blueprint",
        workspace_root=str(tmp_path),
    )
    static_proj = RunProjection.model_validate(
        build_run_projection(store, tmp_path, "run-static-1")
    )
    assert static_proj.dynamic_execution_graph is None

    # Dynamic stop-loss run adds argus -> zeus escalate edge
    orch_id = "orch-stop-loss-1"
    store.create_run(
        run_id=orch_id,
        title="Stop loss run",
        mode=RunMode.EXECUTION,
        workflow_name="hermes_orchestrator",
        workspace_root=str(tmp_path),
    )
    store.append_event(
        run_id=orch_id,
        stage="verify",
        event_type=VERIFICATION_EVENT_ROUND_COMPLETED,
        actor="argus",
        payload={"round": 2, "max_rounds": 2, "verdict": "fail", "blocking_count": 2},
    )
    store.append_event(
        run_id=orch_id,
        stage="verify",
        event_type=VERIFICATION_EVENT_STOP_LOSS_ESCALATED,
        actor="argus",
        payload={"round": 2, "summary": "2-round stop loss hit"},
    )
    proj = RunProjection.model_validate(build_run_projection(store, tmp_path, orch_id))
    assert proj.dynamic_execution_graph is not None
    assert proj.dynamic_execution_graph.stop_loss_triggered is True
    assert proj.dynamic_execution_graph.latest_verdict == "stop_loss"
    assert any(
        e.kind == "escalate" and e.source == "argus:round-2" and e.target == "zeus"
        for e in proj.dynamic_execution_graph.edges
    )


def test_stop_loss_unlock_round3_pass_and_hermes_verifier_round_tokens(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "runs.db")
    orch_id = "orch-unlock-r3-pass"
    store.create_run(
        run_id=orch_id,
        title="Unlock round 3 after 2-round stop-loss",
        mode=RunMode.EXECUTION,
        workflow_name="hermes_orchestrator",
        workspace_root=str(tmp_path),
        budget_policy=BudgetPolicy(max_llm_calls=40),
    )
    store.set_run_status(orch_id, RunStatus.RUNNING, actor="zeus", stage="orchestrate")
    store.record_external_llm_usage(
        orch_id, actor="hermes", purpose="orchestrate", input_tokens=400, output_tokens=100
    )

    for rnd, verdict, inp, out in [
        (1, "fail", 900, 300),
        (2, "fail", 1100, 400),
    ]:
        store.append_event(
            run_id=orch_id,
            stage="verify",
            event_type=VERIFICATION_EVENT_ROUND_STARTED,
            actor="hermes",
            payload={
                "round": rnd,
                "max_rounds": 2,
                "verifier_driver": "pi",
                "verifier_model": "gemini-4-carbon",
            },
        )
        store.record_external_llm_usage(
            orch_id,
            actor=f"hermes_verifier:round_{rnd}",
            purpose="verify",
            input_tokens=inp,
            output_tokens=out,
        )
        store.append_event(
            run_id=orch_id,
            stage="verify",
            event_type=VERIFICATION_EVENT_ROUND_COMPLETED,
            actor="argus",
            payload={
                "round": rnd,
                "max_rounds": 2,
                "verdict": verdict,
                "blocking_count": 1,
                "duration_ms": 3000,
            },
        )

    store.append_event(
        run_id=orch_id,
        stage="verify",
        event_type=VERIFICATION_EVENT_STOP_LOSS_ESCALATED,
        actor="argus",
        payload={"round": 2, "summary": "2-round stop-loss escalated to Zeus"},
    )
    store.append_event(
        run_id=orch_id,
        stage="verify",
        event_type=VERIFICATION_EVENT_EXTRA_ROUND_UNLOCKED,
        actor="zeus",
        payload={"reason": "User unlocked round 3"},
    )
    store.append_event(
        run_id=orch_id,
        stage="verify",
        event_type=VERIFICATION_EVENT_ROUND_STARTED,
        actor="hermes",
        payload={
            "round": 3,
            "max_rounds": 3,
            "verifier_driver": "pi",
            "verifier_model": "gemini-4-carbon",
        },
    )
    store.record_external_llm_usage(
        orch_id,
        actor="hermes_verifier:round_3",
        purpose="verify",
        input_tokens=1300,
        output_tokens=500,
    )
    store.append_event(
        run_id=orch_id,
        stage="verify",
        event_type=VERIFICATION_EVENT_ROUND_COMPLETED,
        actor="argus",
        payload={
            "round": 3,
            "max_rounds": 3,
            "verdict": "pass",
            "blocking_count": 0,
            "duration_ms": 2800,
        },
    )
    store.set_run_status(orch_id, RunStatus.COMPLETED, actor="hermes", stage="verify")

    proj = RunProjection.model_validate(build_run_projection(store, tmp_path, orch_id))
    graph = proj.dynamic_execution_graph
    assert graph is not None
    assert graph.stop_loss_triggered is False
    assert graph.latest_verdict == "pass"
    assert graph.latest_round == 3

    zeus_node = next(n for n in graph.nodes if n.node_id == "zeus")
    assert zeus_node.status == "completed"
    assert zeus_node.verdict is None

    # Historical escalate edge stays anchored to round 2, never round 3
    esc_edges = [e for e in graph.edges if e.kind == "escalate"]
    assert len(esc_edges) == 1
    assert esc_edges[0].source == "argus:round-2"

    # Per-round Argus tokens & model metadata captured from hermes_verifier:round_<N>
    r1 = next(n for n in graph.nodes if n.node_id == "argus:round-1")
    r2 = next(n for n in graph.nodes if n.node_id == "argus:round-2")
    r3 = next(n for n in graph.nodes if n.node_id == "argus:round-3")
    assert r1.total_tokens == 1200
    assert r2.total_tokens == 1500
    assert r3.total_tokens == 1800
    assert r3.driver_name == "pi"
    assert r3.model == "gemini-4-carbon"

    argus_role = next(r for r in graph.role_breakdown if r.role_id == "argus")
    hermes_role = next(r for r in graph.role_breakdown if r.role_id == "hermes")
    assert argus_role.total_tokens == 4500
    assert argus_role.calls == 3
    assert hermes_role.total_tokens == 500
    assert graph.total_tokens == proj.budget.total_tokens
    assert graph.plan_progress.planned_remaining == 0
    assert graph.plan_progress.includes_verify_fence is False


def test_v041_dual_layer_in_place_materialization_replan_and_irreversible_history(
    tmp_path: Path,
) -> None:
    """In-place materialization, replanning without losing solid facts, and dashed edges."""
    from olympus.session.worker_orchestrator import WorkerOrchestrator

    store = RunStore(tmp_path / "runs.db")
    run_id = "orch-v041-replan"
    store.create_run(
        run_id=run_id,
        title="Dual-layer dynamic topology test",
        mode=RunMode.EXECUTION,
        workflow_name="hermes_orchestrator",
        workspace_root=str(tmp_path),
        budget_policy=BudgetPolicy(max_llm_calls=40),
    )
    store.set_run_status(run_id, RunStatus.RUNNING, actor="zeus", stage="orchestrate")
    base = datetime(2026, 12, 28, 10, 0, 0, tzinfo=UTC)

    orch = WorkerOrchestrator(
        store=store, workspace_root=tmp_path, state_dir=tmp_path / ".olympus"
    )
    # 1. Initial soft plan (zero-lock, purely observational)
    receipt1 = orch.update_plan(
        [
            {
                "id": "step-discover",
                "label": "摸底路由与协议",
                "phase": "discover",
                "status": "done",
            },
            {
                "id": "step-backend",
                "label": "实现后端软计划原语",
                "phase": "implement",
                "status": "in_progress",
                "depends_on": ["step-discover"],
            },
            {
                "id": "step-frontend",
                "label": "实现前端双态拓扑",
                "phase": "implement",
                "status": "pending",
                "depends_on": ["step-backend"],
            },
            {
                "id": "step-tests",
                "label": "补齐契约与端到端单测",
                "phase": "verify",
                "status": "pending",
                "depends_on": ["step-frontend"],
            },
        ],
        thread_id="hth-v041",
        run_id=run_id,
        delegation_id="del-v041",
        summary="Initial 4-step plan",
    )
    assert receipt1["ok"] is True
    assert receipt1["step_count"] == 4

    # 2. Spawn real workers: one historical (later dropped) and one matching step-backend
    store.create_hermes_worker(
        WorkerRecord(
            worker_id="wrk-discover-1",
            run_id=run_id,
            thread_id="hth-v041",
            delegation_id="del-v041",
            title="摸底路由与协议",
            worker_role="explorer",
            status="completed",
            driver_name="pi",
            model="gemini-4-neon",
            steps_taken=3,
            input_tokens=400,
            output_tokens=150,
            plan_step_id="step-discover",
            created_at=base,
            updated_at=base + timedelta(seconds=10),
            finished_at=base + timedelta(seconds=10),
        )
    )
    store.create_hermes_worker(
        WorkerRecord(
            worker_id="wrk-backend-1",
            run_id=run_id,
            thread_id="hth-v041",
            delegation_id="del-v041",
            title="实现后端软计划原语",
            worker_role="builder",
            status="running",
            driver_name="pi",
            model="gemini-4-neon",
            steps_taken=2,
            input_tokens=600,
            output_tokens=200,
            plan_step_id="step-backend",
            last_action="edit_file · src/olympus/web/projection.py",
            created_at=base + timedelta(seconds=12),
            updated_at=base + timedelta(seconds=22),
        )
    )

    # Check in-place materialization BEFORE replan
    proj1 = RunProjection.model_validate(build_run_projection(store, tmp_path, run_id))
    g1 = proj1.dynamic_execution_graph
    assert g1 is not None
    ids1 = [n.node_id for n in g1.nodes]
    # step-discover and step-backend materialized into real solid workers (no duplicate ghost!)
    assert "worker:wrk-discover-1" in ids1
    assert "worker:wrk-backend-1" in ids1
    assert "plan:step-discover" not in ids1
    assert "plan:step-backend" not in ids1
    # Unstarted steps remain dashed ghost nodes + 2 deterministic tail fences
    assert "plan:step-frontend" in ids1
    assert "plan:step-tests" in ids1
    assert "fence:argus-verify" in ids1
    assert "fence:l0-delivery" in ids1

    backend_node = next(n for n in g1.nodes if n.node_id == "worker:wrk-backend-1")
    assert backend_node.is_planned is False
    assert backend_node.node_state == "actual"
    assert backend_node.plan_step_id == "step-backend"

    fe_ghost = next(n for n in g1.nodes if n.node_id == "plan:step-frontend")
    assert fe_ghost.is_planned is True
    assert fe_ghost.node_state == "planned"
    assert fe_ghost.plan_depends_on == ["step-backend"]

    # Dashed dependency edge connects materialized worker -> next planned ghost step
    assert any(
        e.source == "worker:wrk-backend-1"
        and e.target == "plan:step-frontend"
        and e.is_planned is True
        and e.kind == "plan_flow"
        for e in g1.edges
    )
    assert any(
        e.source == "plan:step-tests"
        and e.target == "fence:argus-verify"
        and e.is_planned is True
        and e.kind == "fence_flow"
        for e in g1.edges
    )
    assert g1.plan_progress.completed_facts == 1
    assert g1.plan_progress.running_facts == 1
    assert g1.plan_progress.planned_remaining == sum(1 for n in g1.nodes if n.is_planned)
    assert g1.plan_progress.planned_remaining == 4  # 2 soft steps + 2 tail fences
    assert g1.plan_progress.includes_verify_fence is True
    assert g1.plan_progress.has_soft_plan is True
    assert g1.plan_progress.next_step_label == "实现前端双态拓扑"

    # 3. Dynamic replan: delete step-discover & step-tests, add step-css, mark step-skip skipped
    orch.update_plan(
        [
            {
                "id": "step-backend",
                "label": "实现后端软计划原语",
                "phase": "implement",
                "status": "done",
            },
            {
                "id": "step-skip",
                "label": "已取消的旧方案",
                "phase": "other",
                "status": "skipped",
            },
            {
                "id": "step-frontend",
                "label": "实现前端双态拓扑与主屏卡片",
                "phase": "implement",
                "status": "pending",
                "depends_on": ["step-backend"],
            },
        ],
        thread_id="hth-v041",
        run_id=run_id,
        summary="Replanned after scope simplification",
    )

    proj2 = RunProjection.model_validate(build_run_projection(store, tmp_path, run_id))
    g2 = proj2.dynamic_execution_graph
    assert g2 is not None
    ids2 = [n.node_id for n in g2.nodes]
    # Historical solid worker wrk-discover-1 stays intact even after step-discover is deleted!
    assert "worker:wrk-discover-1" in ids2
    assert "worker:wrk-backend-1" in ids2
    # Skipped & removed future steps do not appear as ghosts
    assert "plan:step-skip" not in ids2
    assert "plan:step-tests" not in ids2
    assert "plan:step-frontend" in ids2
    assert "fence:argus-verify" in ids2
    assert "fence:l0-delivery" in ids2
    assert g2.plan_progress.planned_remaining == 3


def test_v041_no_update_plan_fallback_and_tail_fence_convergence(tmp_path: Path) -> None:
    """Graceful fallback without update_plan + Argus running & terminal convergence."""
    store = RunStore(tmp_path / "runs.db")
    run_id = "orch-v041-fallback"
    store.create_run(
        run_id=run_id,
        title="No soft plan fallback run",
        mode=RunMode.EXECUTION,
        workflow_name="hermes_orchestrator",
        workspace_root=str(tmp_path),
    )
    store.set_run_status(run_id, RunStatus.RUNNING, actor="zeus", stage="orchestrate")
    base = datetime(2026, 12, 28, 11, 0, 0, tzinfo=UTC)

    store.create_hermes_worker(
        WorkerRecord(
            worker_id="wrk-impl-1",
            run_id=run_id,
            thread_id="hth-fb",
            title="Fix auth middleware",
            worker_role="builder",
            status="completed",
            driver_name="pi",
            model="gemini-4-neon",
            created_at=base,
            updated_at=base + timedelta(seconds=15),
            finished_at=base + timedelta(seconds=15),
        )
    )

    # Phase A: No update_plan called -> tail fences still mounted automatically
    proj_a = RunProjection.model_validate(build_run_projection(store, tmp_path, run_id))
    ga = proj_a.dynamic_execution_graph
    assert ga is not None
    assert ga.plan_progress.has_soft_plan is False
    assert ga.plan_progress.completed_facts == 1
    assert ga.plan_progress.running_facts == 0
    assert ga.plan_progress.planned_remaining == 2
    assert ga.plan_progress.includes_verify_fence is True
    assert ga.plan_progress.next_step_label == "Test-Diff 审计 & Argus 独立验货"
    assert {n.node_id for n in ga.nodes if n.is_planned} == {
        "fence:argus-verify",
        "fence:l0-delivery",
    }

    # Phase B: Argus independent_verify actually starts -> verify fence converges in place!
    store.append_event(
        run_id=run_id,
        stage="verify",
        event_type=VERIFICATION_EVENT_ROUND_STARTED,
        actor="argus",
        payload={"round": 1, "max_rounds": 2, "verifier_driver": "pi"},
    )
    proj_b = RunProjection.model_validate(build_run_projection(store, tmp_path, run_id))
    gb = proj_b.dynamic_execution_graph
    assert gb is not None
    assert "argus:round-1" in {n.node_id for n in gb.nodes if not n.is_planned}
    assert "fence:argus-verify" not in {n.node_id for n in gb.nodes}
    assert "fence:l0-delivery" in {n.node_id for n in gb.nodes if n.is_planned}
    assert gb.plan_progress.running_facts == 1
    assert gb.plan_progress.planned_remaining == 1
    assert gb.plan_progress.includes_verify_fence is False
    assert gb.plan_progress.next_step_label == "L0 验货交付"

    # Phase C: Argus PASS & run COMPLETED -> all tail fences converge cleanly
    store.append_event(
        run_id=run_id,
        stage="verify",
        event_type=VERIFICATION_EVENT_ROUND_COMPLETED,
        actor="argus",
        payload={"round": 1, "max_rounds": 2, "verdict": "pass", "blocking_count": 0},
    )
    store.set_run_status(run_id, RunStatus.COMPLETED, actor="hermes", stage="verify")
    proj_c = RunProjection.model_validate(build_run_projection(store, tmp_path, run_id))
    gc = proj_c.dynamic_execution_graph
    assert gc is not None
    assert all(not n.is_planned for n in gc.nodes)
    assert gc.plan_progress.completed_facts == 2
    assert gc.plan_progress.running_facts == 0
    assert gc.plan_progress.planned_remaining == 0
    assert gc.plan_progress.includes_verify_fence is False
    assert gc.plan_progress.next_step_label is None


def test_v041_update_plan_mcp_tool_validation_and_telemetry(tmp_path: Path) -> None:
    """HermesToolkit & HermesMcpBridge expose update_plan with validation and zero blocking."""
    import json

    from olympus.session.hermes import HermesToolkit, load_workflow_catalog
    from olympus.session.hermes_mcp import HermesMcpBridge, extract_plan_update_telemetry
    from olympus.session.worker_orchestrator import WorkerOrchestrator

    store = RunStore(tmp_path / "runs.db")
    orch = WorkerOrchestrator(
        store=store, workspace_root=tmp_path, state_dir=tmp_path / ".olympus"
    )
    toolkit = HermesToolkit(
        store=store,
        catalog=load_workflow_catalog(),
        run_dispatcher=None,
        workspace_root=tmp_path,
        worker_orchestrator=orch,
        thread_id="hth-mcp-plan",
    )
    bridge = HermesMcpBridge(toolkit=toolkit)
    tool_names = {t["name"] for t in bridge._list_mcp_tools()}
    assert "update_plan" in tool_names
    spawn_schema = next(t for t in bridge._list_mcp_tools() if t["name"] == "spawn_worker")
    assert "plan_step_id" in spawn_schema["inputSchema"]["properties"]

    # Valid call succeeds & extracts telemetry
    raw_ok = toolkit.execute(
        "update_plan",
        {
            "steps": [
                {"id": "s1", "label": "Inspect", "phase": "discover", "status": "in_progress"},
                {"id": "s2", "label": "Implement", "depends_on": ["s1"]},
            ],
            "summary": "2-step plan",
        },
    )
    parsed = json.loads(raw_ok)
    assert parsed["ok"] is True
    assert parsed["step_count"] == 2
    telemetry = extract_plan_update_telemetry("update_plan", raw_ok)
    assert telemetry is not None
    assert telemetry["step_ids"] == ["s1", "s2"]

    # Duplicate step IDs & >20 steps rejected cleanly without crashing
    dup_err = toolkit.execute(
        "update_plan",
        {"steps": [{"id": "dup", "label": "A"}, {"id": "dup", "label": "B"}]},
    )
    assert dup_err.startswith("Error:")

    too_many_err = toolkit.execute(
        "update_plan",
        {"steps": [{"id": f"s{i}", "label": f"Step {i}"} for i in range(21)]},
    )
    assert too_many_err.startswith("Error:")

    # Carbon R1 P1-1: update_plan advances backing run to RUNNING immediately (before spawn_worker)
    backing_run = store.get_run(parsed["run_id"])
    assert backing_run["status"] == RunStatus.RUNNING


def test_v041_verifier_worker_plan_step_id_materializes_in_place(tmp_path: Path) -> None:
    """Carbon R1 P1-2: verifier worker with plan_step_id materializes without duplicate ghost."""
    from olympus.session.worker_orchestrator import WorkerOrchestrator

    store = RunStore(tmp_path / "runs.db")
    orch = WorkerOrchestrator(
        store=store, workspace_root=tmp_path, state_dir=tmp_path / ".olympus"
    )
    receipt = orch.update_plan(
        [
            {"id": "step-impl", "label": "Implement fix", "phase": "implement", "status": "done"},
            {
                "id": "step-verify",
                "label": "Targeted verifier pass",
                "phase": "verify",
                "status": "pending",
                "depends_on": ["step-impl"],
            },
        ],
        thread_id="hth-verifier-mat",
    )
    run_id = receipt["run_id"]
    # Backing run already RUNNING from update_plan alone (P1-1)
    assert store.get_run(run_id)["status"] == RunStatus.RUNNING

    base = datetime(2026, 12, 28, 12, 0, 0, tzinfo=UTC)
    store.create_hermes_worker(
        WorkerRecord(
            worker_id="wrk-impl-v",
            run_id=run_id,
            thread_id="hth-verifier-mat",
            title="Implement fix",
            worker_role="builder",
            status="completed",
            driver_name="pi",
            plan_step_id="step-impl",
            created_at=base,
            updated_at=base + timedelta(seconds=10),
            finished_at=base + timedelta(seconds=10),
        )
    )
    store.create_hermes_worker(
        WorkerRecord(
            worker_id="wrk-ver-v",
            run_id=run_id,
            thread_id="hth-verifier-mat",
            title="Targeted verifier pass",
            worker_role="verifier",
            status="running",
            driver_name="pi",
            plan_step_id="step-verify",
            created_at=base + timedelta(seconds=12),
            updated_at=base + timedelta(seconds=15),
        )
    )

    # Branch A: verifier worker without verification.round_started events
    proj_a = RunProjection.model_validate(build_run_projection(store, tmp_path, run_id))
    ga = proj_a.dynamic_execution_graph
    assert ga is not None
    assert "plan:step-verify" not in {n.node_id for n in ga.nodes}
    ver_node_a = next(n for n in ga.nodes if n.node_id == "argus:worker-wrk-ver-v")
    assert ver_node_a.plan_step_id == "step-verify"
    assert ver_node_a.is_planned is False
    assert ga.plan_progress.running_facts == 1
    assert ga.plan_progress.planned_remaining == 1  # only fence:l0-delivery remains
    assert ga.plan_progress.next_step_label == "L0 验货交付"

    # Branch B: with verification.round_started event matching verifier worker
    store.append_event(
        run_id=run_id,
        stage="verify",
        event_type=VERIFICATION_EVENT_ROUND_STARTED,
        actor="argus",
        payload={"round": 1, "max_rounds": 2, "verifier_driver": "pi"},
    )
    proj_b = RunProjection.model_validate(build_run_projection(store, tmp_path, run_id))
    gb = proj_b.dynamic_execution_graph
    assert gb is not None
    assert "plan:step-verify" not in {n.node_id for n in gb.nodes}
    ver_node_b = next(n for n in gb.nodes if n.node_id == "argus:round-1")
    assert ver_node_b.plan_step_id == "step-verify"
    assert gb.plan_progress.planned_remaining == 1
    assert gb.plan_progress.next_step_label == "L0 验货交付"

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


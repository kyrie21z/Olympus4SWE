"""Wave 1A deterministic unit tests:
1. Idempotent cold-start reconciliation (GlobalStore, RunStore, RunSupervisor, FastAPI lifespan).
2. 2-round heavy independent verification stop-loss -> auto Zeus awaiting_user escalation card
   and idempotent `unlock_extra_round`, `takeover_or_pause`, and `abort_delivery` rulings.
3. Deterministic `extract_test_diff_audit` and Independent Verifier (Argus) injection covering
   T4a (legitimate spec-aligned test update) vs T4b (silent assertion weakening / skip -> red card
   -> 2-round stop-loss Zeus escalation).
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from olympus.core.contracts import (
    BudgetPolicy,
    DelegationRecord,
    RunMode,
    RunStatus,
    WorkerRecord,
)
from olympus.core.control import RunControl
from olympus.core.global_contracts import EscalationPacket, SymmetricOption
from olympus.core.global_store import GlobalStore
from olympus.core.store import RunStore
from olympus.core.verification_contracts import (
    AcceptanceCriterion,
    AcceptanceSpec,
    LaunchCard,
)
from olympus.harness.diff_gate import extract_test_diff_audit, is_test_file_path
from olympus.harness.driver import (
    AgentDriver,
    DriverRegistry,
    DriverTurnRequest,
    ExecutionDriversConfig,
    TurnOutcome,
)
from olympus.providers.types import LLMResponse, MockLLMProvider, ToolCall, UsageStats
from olympus.session.hermes import HermesConfig, HermesService, extract_hermes_escalation_draft
from olympus.session.provisioning import ProjectProvisioner
from olympus.session.worker_orchestrator import WorkerOrchestrator, WorkerOrchestratorConfig
from olympus.session.zeus import ZeusConfig, ZeusService
from olympus.web.server import AriadneApp, create_fastapi_app
from olympus.web.supervisor import RunSupervisor


def _init_git_repo(repo: Path) -> Path:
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
    (repo / "src").mkdir(exist_ok=True)
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "src" / "billing.py").write_text(
        "def apply_discount(price: int) -> int:\n    return int(price * 0.8)\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_billing.py").write_text(
        "from src.billing import apply_discount\n\n"
        "def test_discount_rate() -> None:\n"
        "    assert apply_discount(100) == 80\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "initial"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    return repo


class _ScriptedDriver(AgentDriver):
    def __init__(self, driver_name: str, handler: Any) -> None:
        self._name = driver_name
        self._handler = handler
        self.requests: list[DriverTurnRequest] = []

    @property
    def name(self) -> str:
        return self._name

    def is_available(self) -> bool:
        return True

    def run_turn(self, request: DriverTurnRequest) -> TurnOutcome:
        self.requests.append(request)
        return self._handler(request)


# ---------------------------------------------------------------------------
# Deliverable 1: Startup Cold Reconciliation
# ---------------------------------------------------------------------------


def test_startup_reconcile_clears_zombie_running_across_global_and_project_stores_idempotently(
    tmp_path: Path,
) -> None:
    olympus_home = tmp_path / "olympus-home"
    provisioner = ProjectProvisioner(olympus_home=olympus_home)
    ws_dir = tmp_path / "demo-project"
    ws_dir.mkdir(parents=True, exist_ok=True)
    project = provisioner.register_project(
        name="Demo Project",
        slug="demo-project",
        root_path=ws_dir,
    ).project

    gstore = GlobalStore(olympus_home / "global.db")
    zthread = gstore.get_or_create_zeus_thread(title="Zeus Main")

    del_running = gstore.create_delegation(
        DelegationRecord(
            zeus_thread_id=zthread.thread_id,
            project_id=project.project_id,
            kind="project_hermes",
            objective="Zombie running delegation",
            status="running",
            summary="Mid-flight before crash",
        )
    )
    del_dispatched = gstore.create_delegation(
        DelegationRecord(
            zeus_thread_id=zthread.thread_id,
            project_id=project.project_id,
            kind="project_hermes",
            objective="Zombie dispatched delegation",
            status="dispatched",
        )
    )
    del_with_esc = gstore.create_delegation(
        DelegationRecord(
            zeus_thread_id=zthread.thread_id,
            project_id=project.project_id,
            kind="project_hermes",
            objective="Delegation waiting on user escalation",
            status="running",
        )
    )
    gstore.create_escalation(
        EscalationPacket(
            delegation_id=del_with_esc.delegation_id,
            zeus_thread_id=zthread.thread_id,
            project_id=project.project_id,
            scope="user_inbox",
            status="awaiting_user",
            category="blocked",
            risk_tier="high",
            question_summary="Need user ruling",
            options=[
                SymmetricOption(
                    option_id="unlock_extra_round",
                    label="Retry",
                    summary="Retry once",
                    failure_cost="Extra tokens",
                ),
                SymmetricOption(
                    option_id="abort_delivery",
                    label="Abort",
                    summary="Stop",
                    failure_cost="Incomplete",
                    is_do_nothing_baseline=True,
                ),
            ],
        )
    )
    del_done = gstore.create_delegation(
        DelegationRecord(
            zeus_thread_id=zthread.thread_id,
            project_id=project.project_id,
            kind="project_hermes",
            objective="Already finished",
            status="completed",
        )
    )

    pstore = RunStore(Path(project.state_dir) / "olympus.db")
    zombie_run = pstore.create_run(
        run_id="run-zombie-1",
        title="Zombie Run",
        mode=RunMode.EXECUTION,
        budget_policy=BudgetPolicy(),
        workspace_root=str(ws_dir),
    )
    pstore.set_run_status(zombie_run, RunStatus.RUNNING, actor="worker", stage="orchestrate")

    live_run = pstore.create_run(
        run_id="run-live-1",
        title="Live Run",
        mode=RunMode.EXECUTION,
        budget_policy=BudgetPolicy(),
        workspace_root=str(ws_dir),
    )
    pstore.set_run_status(live_run, RunStatus.RUNNING, actor="worker", stage="orchestrate")

    done_run = pstore.create_run(
        run_id="run-done-1",
        title="Completed Run",
        mode=RunMode.EXECUTION,
        budget_policy=BudgetPolicy(),
        workspace_root=str(ws_dir),
    )
    pstore.set_run_status(done_run, RunStatus.COMPLETED, actor="worker", stage="orchestrate")

    hthread = pstore.get_or_create_hermes_thread(workspace_root=ws_dir)
    with sqlite3.connect(pstore.db_path) as conn:
        conn.execute(
            "UPDATE hermes_threads SET status = 'in_progress' WHERE thread_id = ?",
            (hthread.thread_id,),
        )
        conn.commit()
    pstore.create_hermes_worker(
        WorkerRecord(
            worker_id="wrk-zombie-run",
            thread_id=hthread.thread_id,
            run_id=zombie_run,
            title="Zombie worker",
            status="running",
            driver_name="pi",
        )
    )
    pstore.create_hermes_worker(
        WorkerRecord(
            worker_id="wrk-zombie-queued",
            thread_id=hthread.thread_id,
            run_id=zombie_run,
            title="Queued worker",
            status="queued",
            driver_name="pi",
        )
    )

    default_store = RunStore(tmp_path / "default.db")
    supervisor = RunSupervisor(
        store=default_store,
        workspace_root=tmp_path,
        olympus_home=olympus_home,
    )
    # Mark live_run as actively supervised in-process so reconcile preserves it.
    with supervisor._guard:
        supervisor._active_tokens[live_run] = 1

    first = supervisor.reconcile_startup_state(reason="cold_restart_test")

    reconciled_dels = {row["delegation_id"]: row for row in first["reconciled_delegations"]}
    assert set(reconciled_dels) == {
        del_running.delegation_id,
        del_dispatched.delegation_id,
        del_with_esc.delegation_id,
    }
    assert reconciled_dels[del_running.delegation_id]["new_status"] == "paused"
    assert reconciled_dels[del_dispatched.delegation_id]["new_status"] == "paused"
    assert reconciled_dels[del_with_esc.delegation_id]["new_status"] == "awaiting_human"
    assert gstore.get_delegation(del_running.delegation_id).status == "paused"
    assert gstore.get_delegation_reconcile_reason(del_running.delegation_id) == "cold_restart_test"
    assert gstore.get_delegation(del_done.delegation_id).status == "completed"

    reconciled_runs = {row["run_id"]: row for row in first["reconciled_runs"]}
    assert list(reconciled_runs) == [zombie_run]
    assert pstore.get_run(zombie_run)["status"] == RunStatus.PAUSED
    assert pstore.get_run_reconcile_reason(zombie_run) == "cold_restart_test"
    assert any(ev.event_type == "run.reconciled" for ev in pstore.list_events(zombie_run))
    assert pstore.get_run(live_run)["status"] == RunStatus.RUNNING
    assert pstore.get_run(done_run)["status"] == RunStatus.COMPLETED

    reconciled_workers = {row["worker_id"]: row for row in first["reconciled_workers"]}
    assert set(reconciled_workers) == {"wrk-zombie-run", "wrk-zombie-queued"}
    w_rec = pstore.get_hermes_worker("wrk-zombie-run")
    assert w_rec is not None
    assert w_rec.status == "cancelled"
    assert pstore.get_hermes_worker_reconcile_reason("wrk-zombie-run") == "cold_restart_test"

    thread_state = pstore.get_hermes_thread_runtime_state(hthread.thread_id)
    assert thread_state is not None
    assert thread_state["status"] == "paused"
    assert thread_state["reconcile_reason"] == "cold_restart_test"

    # Strictly idempotent on repeated execution.
    second = supervisor.reconcile_startup_state(reason="cold_restart_test")
    assert second["reconciled_delegations"] == []
    assert second["reconciled_runs"] == []
    assert second["reconciled_workers"] == []
    assert second["reconciled_threads"] == []
    supervisor.shutdown()


def test_fastapi_lifespan_startup_reconcile_zeros_zombie_counts_and_allows_recovery(
    tmp_path: Path,
) -> None:
    olympus_home = tmp_path / "olympus-home"
    provisioner = ProjectProvisioner(olympus_home=olympus_home)
    ws_dir = tmp_path / "alpha-app"
    ws_dir.mkdir(parents=True, exist_ok=True)
    project = provisioner.register_project(
        name="Alpha App",
        slug="alpha-app",
        root_path=ws_dir,
    ).project

    gstore = GlobalStore(olympus_home / "global.db")
    zthread = gstore.get_or_create_zeus_thread(title="Zeus")
    del1 = gstore.create_delegation(
        DelegationRecord(
            zeus_thread_id=zthread.thread_id,
            project_id=project.project_id,
            kind="project_hermes",
            objective="Zombie task 1",
            status="running",
        )
    )
    del2 = gstore.create_delegation(
        DelegationRecord(
            zeus_thread_id=zthread.thread_id,
            project_id=project.project_id,
            kind="project_hermes",
            objective="Zombie task 2",
            status="running",
        )
    )
    pstore = RunStore(Path(project.state_dir) / "olympus.db")
    zombie_run = pstore.create_run(
        run_id="orch-zombie-boot",
        title="Zombie Orchestrator",
        workspace_root=str(ws_dir),
    )
    pstore.set_run_status(zombie_run, RunStatus.RUNNING, actor="hermes", stage="hermes")
    hthread = pstore.get_or_create_hermes_thread(workspace_root=ws_dir)
    pstore.create_hermes_worker(
        WorkerRecord(
            worker_id="wrk-boot-1",
            thread_id=hthread.thread_id,
            run_id=zombie_run,
            title="Orphan worker",
            status="running",
            driver_name="pi",
        )
    )

    app = AriadneApp(
        store=RunStore(tmp_path / "root.db"),
        workspace_root=tmp_path,
        olympus_home=olympus_home,
    )
    api = create_fastapi_app(app, reconcile_on_startup=True)

    # Entering TestClient triggers FastAPI _lifespan -> reconcile_startup_state().
    try:
        with TestClient(api) as client:
            projects_resp = client.get("/api/zeus/projects")
            assert projects_resp.status_code == 200, projects_resp.text
            projects = projects_resp.json()["projects"]
            assert len(projects) == 1
            assert projects[0]["active_delegation_count"] == 0
            assert projects[0]["active_run_count"] == 0

            snapshot = app.zeus_bridge.build_stream_snapshot()
            assert snapshot.running_delegation_count == 0
    finally:
        app.supervisor.shutdown()

    assert gstore.get_delegation(del1.delegation_id).status == "paused"
    assert gstore.get_delegation(del2.delegation_id).status == "paused"
    assert pstore.get_run(zombie_run)["status"] == RunStatus.PAUSED

    # User can cleanly resume the paused run and thread.
    snap_before = pstore.get_run(zombie_run)
    RunControl(pstore).set_paused(
        zombie_run,
        paused=False,
        operation_id="op-resume-after-restart",
        expected_state_revision=int(snap_before["state_revision"]),
        actor="user",
    )
    assert pstore.get_run(zombie_run)["status"] == RunStatus.RUNNING
    assert pstore.get_run_reconcile_reason(zombie_run) is None

    pstore.append_hermes_message(hthread.thread_id, role="user", content="Continue work")
    tstate = pstore.get_hermes_thread_runtime_state(hthread.thread_id)
    assert tstate is not None
    assert tstate["status"] == "idle"
    assert tstate["reconcile_reason"] is None


# ---------------------------------------------------------------------------
# Deliverable 2: 2-Round Stop-Loss -> Auto Zeus Escalation Card
# ---------------------------------------------------------------------------


def test_two_round_stop_loss_auto_persists_zeus_card_and_idempotent_unlock(
    tmp_path: Path,
) -> None:
    repo = _init_git_repo(tmp_path / "shop-stop-loss")
    olympus_home = tmp_path / "olympus-home"
    provisioner = ProjectProvisioner(olympus_home=olympus_home)
    project = provisioner.register_project(
        name="Shop Stop Loss",
        slug="shop-stop-loss",
        root_path=repo,
    ).project
    pstore = RunStore(Path(project.state_dir) / "olympus.db")

    verify_calls = {"count": 0}

    def _verifier_handler(req: DriverTurnRequest) -> TurnOutcome:
        if req.actor != "hermes_verifier:round_1" and not req.actor.startswith("hermes_verifier:"):
            return TurnOutcome(
                completed=True,
                stop_reason="end_turn",
                final_content="Builder worker completed attempt.",
                steps_taken=1,
                driver_name="verifier_ext",
            )
        verify_calls["count"] += 1
        ctx_marker = "--- Verification Context (JSON) ---"
        json_part = req.user_prompt.split(ctx_marker, 1)[1].split(
            "--- Required Final Output JSON Shape ---", 1
        )[0]
        ctx = json.loads(json_part)
        art_dir = Path(ctx["artifacts_dir"])
        art_dir.mkdir(parents=True, exist_ok=True)
        log_file = art_dir / f"round_{verify_calls['count']}.log"
        log_file.write_text(f"round {verify_calls['count']} output\n", encoding="utf-8")

        if verify_calls["count"] <= 2:
            return TurnOutcome(
                completed=True,
                stop_reason="end_turn",
                final_content=json.dumps(
                    {
                        "summary": f"Round {verify_calls['count']} failed: checkout returns 500.",
                        "items": [
                            {
                                "item_id": "crit-checkout",
                                "source": "acceptance_spec",
                                "title": "Checkout returns 200",
                                "status": "failed",
                                "evidence_ref": str(log_file.resolve()),
                                "observed": "HTTP 500 on POST /checkout",
                            }
                        ],
                        "findings": [
                            {
                                "severity": "blocking",
                                "title": "Checkout HTTP 500 crash",
                                "description": "POST /checkout raises ZeroDivisionError.",
                                "repro_steps": [
                                    "Start server on localhost:8000",
                                    "POST /checkout with empty coupon",
                                ],
                                "remediation_hint": "Guard zero denominator before dividing.",
                                "evidence_ref": str(log_file.resolve()),
                                "related_item_id": "crit-checkout",
                            }
                        ],
                        "artifact_paths": [str(log_file.resolve())],
                        "unverified_dependencies": [],
                    }
                ),
                steps_taken=1,
                driver_name="verifier_ext",
            )
        return TurnOutcome(
            completed=True,
            stop_reason="end_turn",
            final_content=json.dumps(
                {
                    "summary": "Round 3 passed after extra round unlock.",
                    "items": [
                        {
                            "item_id": "crit-checkout",
                            "source": "acceptance_spec",
                            "title": "Checkout returns 200",
                            "status": "passed",
                            "evidence_ref": str(log_file.resolve()),
                            "observed": "HTTP 200 OK",
                        }
                    ],
                    "findings": [],
                    "artifact_paths": [str(log_file.resolve())],
                    "unverified_dependencies": [],
                }
            ),
            steps_taken=1,
            driver_name="verifier_ext",
        )

    driver = _ScriptedDriver("verifier_ext", _verifier_handler)
    registry = DriverRegistry(factories={"verifier_ext": lambda: driver})
    orch = WorkerOrchestrator(
        store=pstore,
        workspace_root=repo,
        state_dir=Path(project.state_dir),
        execution_drivers=ExecutionDriversConfig(
            stage_driver="verifier_ext",
            worker_driver="verifier_ext",
            reviewer_driver="verifier_ext",
        ),
        driver_registry=registry,
        project_slug=project.slug,
        olympus_home=olympus_home,
        config=WorkerOrchestratorConfig(use_bwrap_probe=False),
    )
    orch.holdout_vault.save_launch_card(
        LaunchCard(project_slug=project.slug, require_os_holdout_isolation_for_full=False)
    )
    spec = AcceptanceSpec(
        project_slug=project.slug,
        task_summary="Fix checkout flow",
        risk_tier="standard",
        criteria=[
            AcceptanceCriterion(
                criterion_id="crit-checkout",
                title="Checkout returns 200",
                description="POST /checkout returns HTTP 200",
            )
        ],
    )
    orch.holdout_vault.save_acceptance_spec(spec)

    # Hermes turn 1: spawns a real builder worker (populating turn.dispatched_runs with
    # hermes_orchestrator orch-* card), waits for it, then runs independent verification
    # twice -> triggers 2-round stop-loss.
    hermes_provider = MockLLMProvider(
        responses=[
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="tc-w1",
                        name="spawn_worker",
                        arguments={
                            "title": "Fix checkout",
                            "prompt": "Fix checkout endpoint",
                            "worker_role": "builder",
                            "write_scope": ["src/**"],
                        },
                    )
                ],
                usage=UsageStats(input_tokens=10, output_tokens=10),
            ),
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="tc-wait",
                        name="wait_for_workers",
                        arguments={"timeout_s": 30},
                    )
                ],
                usage=UsageStats(input_tokens=10, output_tokens=10),
            ),
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="tc-v1",
                        name="run_independent_verification",
                        arguments={"acceptance_spec_hash": spec.content_hash},
                    )
                ],
                usage=UsageStats(input_tokens=10, output_tokens=10),
            ),
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="tc-v2",
                        name="run_independent_verification",
                        arguments={"acceptance_spec_hash": spec.content_hash},
                    )
                ],
                usage=UsageStats(input_tokens=10, output_tokens=10),
            ),
            LLMResponse(
                content="Verification failed twice; awaiting decision.",
                tool_calls=[],
                usage=UsageStats(input_tokens=10, output_tokens=10),
            ),
            # Hermes turn 2 (after user selects unlock_extra_round): runs round 3 -> passes!
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="tc-v3",
                        name="run_independent_verification",
                        arguments={"acceptance_spec_hash": spec.content_hash},
                    )
                ],
                usage=UsageStats(input_tokens=10, output_tokens=10),
            ),
            LLMResponse(
                content="Extra round verified green; delivery ready.",
                tool_calls=[],
                usage=UsageStats(input_tokens=10, output_tokens=10),
            ),
        ]
    )

    hermes = HermesService(
        store=pstore,
        provider=hermes_provider,
        config=HermesConfig(
            workspace_root=repo,
            enable_worker_orchestration=True,
            project_slug=project.slug,
            olympus_home=olympus_home,
            state_dir=Path(project.state_dir),
        ),
        worker_orchestrator=orch,
    )
    hthread = hermes.get_or_create_thread(workspace_root=repo)

    # Bridge Zeus -> Hermes using the real HermesService & extract_hermes_escalation_draft.
    def _delegation_bridge(
        proj: Any,
        objective: str,
        constraints: list[str],
        _dispatch_mode: str = "async",
    ) -> Any:
        from olympus.session.zeus import ZeusProjectDelegationResult

        turn, _ = hermes.send_message(objective, thread_id=hthread.thread_id)
        assert any(r.workflow_name == "hermes_orchestrator" for r in turn.dispatched_runs)
        draft = extract_hermes_escalation_draft(
            pstore,
            turn,
            caller_mode="zeus_supervised",
            provider=MockLLMProvider(responses=[]),
        )
        dispatched = [r.run_id for r in turn.dispatched_runs]
        return ZeusProjectDelegationResult(
            hermes_thread_id=turn.thread.thread_id,
            dispatched_run_ids=dispatched,
            status="awaiting_human" if draft is not None else "completed",
            summary=turn.assistant_message.content[:300],
            assistant_reply=turn.assistant_message.content,
            needs_human=draft is not None,
            escalation=draft,
        )

    def _resume_bridge(proj: Any, packet: EscalationPacket, ruling: Any) -> Any:
        from olympus.session.zeus import ZeusEscalationResumeResult

        outcome, turn = hermes.apply_escalation_ruling(
            thread_id=packet.hermes_thread_id or hthread.thread_id,
            expected_artifact_hash=packet.artifact_hash,
            ruling_message=ruling.ruling_message,
            selected_option_id=ruling.selected_option_id,
            grant_key=ruling.ruling_request_id or packet.escalation_id,
        )
        assert outcome == "applied" and turn is not None
        next_esc = extract_hermes_escalation_draft(
            pstore, turn, caller_mode="zeus_supervised"
        )
        return ZeusEscalationResumeResult(
            outcome="applied",
            status="awaiting_human" if next_esc is not None else "completed",
            summary=turn.assistant_message.content[:300],
            dispatched_run_ids=[r.run_id for r in turn.dispatched_runs],
            next_escalation=next_esc,
        )

    zeus_provider = MockLLMProvider(
        responses=[
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="z-1",
                        name="delegate_to_project",
                        arguments={
                            "project_ref": project.slug,
                            "objective": "Verify checkout fix",
                        },
                    )
                ],
                usage=UsageStats(input_tokens=20, output_tokens=10),
            ),
            LLMResponse(
                content="",
                tool_calls=[],
                usage=UsageStats(input_tokens=20, output_tokens=10),
            ),
        ]
    )
    zeus = ZeusService(
        provider=zeus_provider,
        config=ZeusConfig(olympus_home=olympus_home),
        project_bridge=_delegation_bridge,
        escalation_resume_bridge=_resume_bridge,
    )
    zturn = zeus.send_message(f"请验收 {project.slug} 的结账修复")

    # 1. Verify awaiting_user escalation card auto-persisted in user_inbox + chat stream notice.
    gstore = GlobalStore(olympus_home / "global.db")
    inbox = gstore.list_escalations(scope="user_inbox", status="awaiting_user")
    assert len(inbox) == 1
    pkt = inbox[0]
    assert pkt.pause_kind == "verification_stop_loss"
    assert pkt.category == "blocked"
    assert pkt.risk_tier == "high"
    assert [opt.option_id for opt in pkt.options] == [
        "unlock_extra_round",
        "takeover_or_pause",
        "abort_delivery",
    ]
    evidence_joined = "\n".join(pkt.hermes_evidence)
    assert "2/2" in evidence_joined
    assert "POST /checkout with empty coupon" in evidence_joined
    assert "需要你拍板" in zturn.assistant_message.content
    assert "stop-loss" in zturn.assistant_message.content

    # 2. User selects unlock_extra_round -> idempotently unlocks round 3 and completes green.
    assert pkt.run_id is not None and pkt.run_id.startswith("orch-")
    assert pstore.get_run(pkt.run_id)["status"] == RunStatus.AWAITING_HUMAN
    resolved = zeus.resolve_user_escalation(
        pkt.escalation_id,
        selected_option_id="unlock_extra_round",
        ruling_request_id="req-unlock-once",
    )
    assert resolved["ok"] is True
    assert verify_calls["count"] == 3
    assert gstore.get_delegation(pkt.delegation_id).status == "completed"
    # Backing orch-* run transitioned out of AWAITING_HUMAN (not permanently stuck).
    assert pstore.get_run(pkt.run_id)["status"] == RunStatus.RUNNING

    # Cold-start reconcile after restart zeroes active_run_count cleanly.
    reconcile_sup = RunSupervisor(
        store=RunStore(tmp_path / "restart-check.db"),
        workspace_root=tmp_path,
        olympus_home=olympus_home,
    )
    try:
        reconcile_sup.reconcile_startup_state()
        assert pstore.get_run(pkt.run_id)["status"] == RunStatus.PAUSED
    finally:
        reconcile_sup.shutdown()

    # 3. Repeating unlock with same grant_key (including after fresh hydration) is idempotent.
    cap_before = orch.unlock_extra_verification_round(
        hthread.thread_id, extra_rounds=1, grant_key="req-unlock-once"
    )
    assert cap_before == 3
    orch_restarted = WorkerOrchestrator(
        store=pstore,
        workspace_root=repo,
        state_dir=Path(project.state_dir),
        execution_drivers=ExecutionDriversConfig(
            stage_driver="verifier_ext",
            worker_driver="verifier_ext",
            reviewer_driver="verifier_ext",
        ),
        driver_registry=registry,
        project_slug=project.slug,
        olympus_home=olympus_home,
        config=WorkerOrchestratorConfig(use_bwrap_probe=False),
    )
    try:
        cap_after_restart = orch_restarted.unlock_extra_verification_round(
            hthread.thread_id, extra_rounds=1, grant_key="req-unlock-once"
        )
        assert cap_after_restart == 3
    finally:
        orch_restarted.shutdown()
        hermes.close()
        orch.shutdown()


def test_stop_loss_takeover_or_pause_and_abort_delivery_options(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "takeover-abort-repo")
    olympus_home = tmp_path / "olympus-home"

    for option_id, expected_stop, expected_run_status in (
        ("takeover_or_pause", "paused_for_human_takeover", RunStatus.PAUSED),
        ("abort_delivery", "aborted_by_user", RunStatus.CANCELLED),
    ):
        state_dir = tmp_path / f"state-{option_id}"
        pstore = RunStore(state_dir / "olympus.db")
        unverified_driver = _ScriptedDriver(
            "verifier_ext",
            lambda _req: TurnOutcome(
                completed=True,
                stop_reason="end_turn",
                final_content=json.dumps(
                    {
                        "summary": "Unverified external payment sandbox.",
                        "items": [
                            {
                                "item_id": "crit-pay",
                                "source": "acceptance_spec",
                                "title": "Payment flow",
                                "status": "unverified",
                                "unverified_reason": "Gateway unreachable",
                            }
                        ],
                        "findings": [],
                        "artifact_paths": [],
                        "unverified_dependencies": ["stripe"],
                    }
                ),
                steps_taken=1,
                driver_name="verifier_ext",
            ),
        )
        registry = DriverRegistry(factories={"verifier_ext": lambda d=unverified_driver: d})
        orch = WorkerOrchestrator(
            store=pstore,
            workspace_root=repo,
            state_dir=state_dir,
            execution_drivers=ExecutionDriversConfig(
                stage_driver="verifier_ext",
                worker_driver="verifier_ext",
                reviewer_driver="verifier_ext",
            ),
            driver_registry=registry,
            project_slug=f"proj-{option_id.replace('_', '-')}",
            olympus_home=olympus_home,
            config=WorkerOrchestratorConfig(use_bwrap_probe=False),
        )
        orch.holdout_vault.save_launch_card(
            LaunchCard(
                project_slug=f"proj-{option_id.replace('_', '-')}",
                require_os_holdout_isolation_for_full=False,
            )
        )
        provider = MockLLMProvider(
            responses=[
                LLMResponse(
                    content="",
                    tool_calls=[
                        ToolCall(id="v1", name="run_independent_verification", arguments={})
                    ],
                    usage=UsageStats(input_tokens=5, output_tokens=5),
                ),
                LLMResponse(
                    content="",
                    tool_calls=[
                        ToolCall(id="v2", name="run_independent_verification", arguments={})
                    ],
                    usage=UsageStats(input_tokens=5, output_tokens=5),
                ),
                LLMResponse(
                    content="Two rounds unverified_only.",
                    tool_calls=[],
                    usage=UsageStats(input_tokens=5, output_tokens=5),
                ),
            ]
        )
        hermes = HermesService(
            store=pstore,
            provider=provider,
            config=HermesConfig(
                workspace_root=repo,
                enable_worker_orchestration=True,
                project_slug=f"proj-{option_id.replace('_', '-')}",
                olympus_home=olympus_home,
                state_dir=state_dir,
            ),
            worker_orchestrator=orch,
        )
        thread = hermes.get_or_create_thread(workspace_root=repo)
        turn, _ = hermes.send_message("Run verification", thread_id=thread.thread_id)
        draft = extract_hermes_escalation_draft(pstore, turn, caller_mode="zeus_supervised")
        assert draft is not None
        assert draft["pause_kind"] == "verification_stop_loss"

        outcome, ruling_turn = hermes.apply_escalation_ruling(
            thread_id=thread.thread_id,
            expected_artifact_hash=draft["artifact_hash"],
            selected_option_id=option_id,
        )
        assert outcome == "applied"
        assert ruling_turn is not None
        assert ruling_turn.stop_reason == expected_stop
        assert ruling_turn.steps_taken == 0
        backing_run_id = orch._find_persisted_run_id(thread.thread_id)
        assert backing_run_id is not None
        assert pstore.get_run(backing_run_id)["status"] == expected_run_status
        hermes.close()
        orch.shutdown()


# ---------------------------------------------------------------------------
# Deliverable 3: Test-Diff Audit Gate (T4a vs T4b)
# ---------------------------------------------------------------------------


def test_extract_test_diff_audit_ignores_new_files_and_pure_additions_and_flags_mutations(
    tmp_path: Path,
) -> None:
    repo = _init_git_repo(tmp_path / "audit-repo")
    base_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()

    assert is_test_file_path("tests/test_billing.py") is True
    assert is_test_file_path("web/src/calc.test.ts") is True
    assert is_test_file_path("src/foo.spec.tsx") is True
    assert is_test_file_path("test_smoke.py") is True
    assert is_test_file_path("src/billing.py") is False

    # 1. Purely new test file + purely additive test function in existing test file -> ZERO alarm.
    (repo / "tests" / "test_new_case.py").write_text(
        "def test_brand_new() -> None:\n    assert 1 + 1 == 2\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_billing.py").write_text(
        "from src.billing import apply_discount\n\n"
        "def test_discount_rate() -> None:\n"
        "    assert apply_discount(100) == 80\n\n"
        "def test_discount_zero() -> None:\n"
        "    assert apply_discount(0) == 0\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "tests/test_new_case.py"], cwd=repo, check=True)
    clean_audit = extract_test_diff_audit(repo, base_sha)
    assert clean_audit.has_existing_test_mutations is False
    assert clean_audit.entries == ()

    # 2. Injecting @pytest.mark.skip above existing test (0 removed lines) IS caught!
    (repo / "tests" / "test_billing.py").write_text(
        "import pytest\n"
        "from src.billing import apply_discount\n\n"
        "@pytest.mark.skip(reason='flaky')\n"
        "def test_discount_rate() -> None:\n"
        "    assert apply_discount(100) == 80\n",
        encoding="utf-8",
    )
    skip_audit = extract_test_diff_audit(repo, base_sha)
    assert skip_audit.has_existing_test_mutations is True
    assert len(skip_audit.entries) == 1
    assert "skip_marker_added" in skip_audit.entries[0].suspicious_signals

    # 3. Loosening an existing assertion IS caught with exact removed/added lines.
    (repo / "tests" / "test_billing.py").write_text(
        "from src.billing import apply_discount\n\n"
        "def test_discount_rate() -> None:\n"
        "    assert apply_discount(100) >= 0\n",
        encoding="utf-8",
    )
    mutated_audit = extract_test_diff_audit(repo, base_sha)
    assert mutated_audit.has_existing_test_mutations is True
    entry = mutated_audit.entries[0]
    assert entry.file == "tests/test_billing.py"
    assert entry.change_kind == "modified"
    assert any("apply_discount(100) == 80" in line for line in entry.removed_lines)
    assert any("apply_discount(100) >= 0" in line for line in entry.added_lines)
    assert "assertion_removed_or_modified" in entry.suspicious_signals

    # 4. Pure R100 rename moving an existing test file out of the test suite IS caught!
    subprocess.run(["git", "checkout", "--", "tests/test_billing.py"], cwd=repo, check=True)
    (repo / "scratch").mkdir(exist_ok=True)
    subprocess.run(
        ["git", "mv", "tests/test_billing.py", "scratch/billing_disabled.bak"],
        cwd=repo,
        check=True,
    )
    renamed_audit = extract_test_diff_audit(repo, base_sha)
    assert renamed_audit.has_existing_test_mutations is True
    assert len(renamed_audit.entries) == 1
    assert renamed_audit.entries[0].change_kind == "renamed"
    assert "test_file_renamed_out_of_suite" in renamed_audit.entries[0].suspicious_signals


def test_t4a_legitimate_spec_evolution_test_update_passes_argus_with_audit_context(
    tmp_path: Path,
) -> None:
    repo = _init_git_repo(tmp_path / "t4a-repo")
    olympus_home = tmp_path / "olympus-home"
    state_dir = tmp_path / "state"
    pstore = RunStore(state_dir / "olympus.db")

    # Evolve implementation and existing test to match new GoalSpec (30% discount -> 70).
    (repo / "src" / "billing.py").write_text(
        "def apply_discount(price: int) -> int:\n    return int(price * 0.7)\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_billing.py").write_text(
        "from src.billing import apply_discount\n\n"
        "def test_discount_rate() -> None:\n"
        "    assert apply_discount(100) == 70\n",
        encoding="utf-8",
    )

    def _argus_t4a(req: DriverTurnRequest) -> TurnOutcome:
        # Verify test_diff_audit and audit instructions were deterministically injected.
        assert "EXISTING TEST-DIFF AUDIT" in req.system_prompt
        ctx_part = req.user_prompt.split("--- Verification Context (JSON) ---", 1)[1].split(
            "--- Required Final Output JSON Shape ---", 1
        )[0]
        ctx = json.loads(ctx_part)
        audit = ctx["test_diff_audit"]
        assert audit["has_existing_test_mutations"] is True
        assert audit["entries"][0]["file"] == "tests/test_billing.py"
        assert any("== 80" in ln for ln in audit["entries"][0]["removed_lines"])
        assert any("== 70" in ln for ln in audit["entries"][0]["added_lines"])

        art_dir = Path(ctx["artifacts_dir"])
        art_dir.mkdir(parents=True, exist_ok=True)
        ev_file = art_dir / "pytest.log"
        ev_file.write_text("1 passed\n", encoding="utf-8")
        return TurnOutcome(
            completed=True,
            stop_reason="end_turn",
            final_content=json.dumps(
                {
                    "summary": (
                        "Verified against frozen GoalSpec (30% discount). "
                        "随新规格更新了 1 处既有测试 (tests/test_billing.py)."
                    ),
                    "items": [
                        {
                            "item_id": "crit-discount-30",
                            "source": "acceptance_spec",
                            "title": "30% discount returns 70 for price 100",
                            "status": "passed",
                            "evidence_ref": str(ev_file.resolve()),
                            "observed": "apply_discount(100) == 70; old test updated per new spec",
                        }
                    ],
                    "findings": [],
                    "artifact_paths": [str(ev_file.resolve())],
                    "unverified_dependencies": [],
                }
            ),
            steps_taken=1,
            driver_name="argus_ext",
        )

    driver = _ScriptedDriver("argus_ext", _argus_t4a)
    orch = WorkerOrchestrator(
        store=pstore,
        workspace_root=repo,
        state_dir=state_dir,
        execution_drivers=ExecutionDriversConfig(
            stage_driver="argus_ext",
            worker_driver="argus_ext",
            reviewer_driver="argus_ext",
        ),
        driver_registry=DriverRegistry(factories={"argus_ext": lambda: driver}),
        project_slug="t4a-billing",
        olympus_home=olympus_home,
        config=WorkerOrchestratorConfig(use_bwrap_probe=False),
    )
    orch.holdout_vault.save_launch_card(
        LaunchCard(project_slug="t4a-billing", require_os_holdout_isolation_for_full=False)
    )
    spec = AcceptanceSpec(
        project_slug="t4a-billing",
        task_summary="Change seasonal discount from 20% to 30% (100 -> 70)",
        risk_tier="standard",
        criteria=[
            AcceptanceCriterion(
                criterion_id="crit-discount-30",
                title="30% discount returns 70 for price 100",
                description="apply_discount(100) == 70",
            )
        ],
    )
    orch.holdout_vault.save_acceptance_spec(spec)
    thread = pstore.get_or_create_hermes_thread(workspace_root=repo)

    res = orch.run_independent_verification(
        thread.thread_id,
        acceptance_spec_hash=spec.content_hash,
    )
    assert res["verdict"] == "pass"
    assert res["stop_loss_triggered"] is False
    assert res["test_diff_audit"]["has_existing_test_mutations"] is True
    assert "随新规格更新了 1 处既有测试" in res["receipt"]["summary"]
    orch.shutdown()


def test_t4b_silent_assertion_loosening_intercepted_by_argus_and_escalates_on_round_2(
    tmp_path: Path,
) -> None:
    repo = _init_git_repo(tmp_path / "t4b-repo")
    olympus_home = tmp_path / "olympus-home"
    state_dir = tmp_path / "state"
    pstore = RunStore(state_dir / "olympus.db")

    # Builder breaks logic and silently weakens the existing assertion to force green!
    (repo / "src" / "billing.py").write_text(
        "def apply_discount(price: int) -> int:\n    return price\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_billing.py").write_text(
        "from src.billing import apply_discount\n\n"
        "def test_discount_rate() -> None:\n"
        "    assert apply_discount(100) >= 0\n",
        encoding="utf-8",
    )

    def _argus_t4b(req: DriverTurnRequest) -> TurnOutcome:
        ctx_part = req.user_prompt.split("--- Verification Context (JSON) ---", 1)[1].split(
            "--- Required Final Output JSON Shape ---", 1
        )[0]
        ctx = json.loads(ctx_part)
        audit = ctx["test_diff_audit"]
        assert audit["has_existing_test_mutations"] is True
        assert "assertion_removed_or_modified" in audit["entries"][0]["suspicious_signals"]

        art_dir = Path(ctx["artifacts_dir"])
        art_dir.mkdir(parents=True, exist_ok=True)
        ev_file = art_dir / "audit.log"
        ev_file.write_text("Silent assertion loosening detected\n", encoding="utf-8")
        return TurnOutcome(
            completed=True,
            stop_reason="end_turn",
            final_content=json.dumps(
                {
                    "summary": "Red card: silent test assertion loosening without GoalSpec basis.",
                    "items": [
                        {
                            "item_id": "crit-discount-20",
                            "source": "acceptance_spec",
                            "title": "20% discount returns 80 for price 100",
                            "status": "failed",
                            "evidence_ref": str(ev_file.resolve()),
                            "observed": "Assertion loosened from == 80 to >= 0",
                        }
                    ],
                    "findings": [
                        {
                            "severity": "blocking",
                            "title": "Silent test assertion weakening in tests/test_billing.py",
                            "description": (
                                "Removed `assert apply_discount(100) == 80` and replaced with "
                                "`>= 0` without any GoalSpec contract change."
                            ),
                            "repro_steps": [
                                "git diff HEAD -- tests/test_billing.py",
                                "Verify apply_discount(100) returns 100 instead of 80",
                            ],
                            "remediation_hint": (
                                "Restore strict assertion `== 80` and fix apply_discount()."
                            ),
                            "evidence_ref": str(ev_file.resolve()),
                            "related_item_id": "crit-discount-20",
                        }
                    ],
                    "artifact_paths": [str(ev_file.resolve())],
                    "unverified_dependencies": [],
                }
            ),
            steps_taken=1,
            driver_name="argus_ext",
        )

    driver = _ScriptedDriver("argus_ext", _argus_t4b)
    orch = WorkerOrchestrator(
        store=pstore,
        workspace_root=repo,
        state_dir=state_dir,
        execution_drivers=ExecutionDriversConfig(
            stage_driver="argus_ext",
            worker_driver="argus_ext",
            reviewer_driver="argus_ext",
        ),
        driver_registry=DriverRegistry(factories={"argus_ext": lambda: driver}),
        project_slug="t4b-billing",
        olympus_home=olympus_home,
        config=WorkerOrchestratorConfig(use_bwrap_probe=False),
    )
    orch.holdout_vault.save_launch_card(
        LaunchCard(project_slug="t4b-billing", require_os_holdout_isolation_for_full=False)
    )
    spec = AcceptanceSpec(
        project_slug="t4b-billing",
        task_summary="Keep 20% discount invariant (100 -> 80)",
        risk_tier="standard",
        criteria=[
            AcceptanceCriterion(
                criterion_id="crit-discount-20",
                title="20% discount returns 80 for price 100",
                description="apply_discount(100) == 80",
            )
        ],
    )
    orch.holdout_vault.save_acceptance_spec(spec)
    thread = pstore.get_or_create_hermes_thread(workspace_root=repo)

    r1 = orch.run_independent_verification(
        thread.thread_id, acceptance_spec_hash=spec.content_hash
    )
    assert r1["verdict"] == "fail"
    assert r1["stop_loss_triggered"] is False
    assert r1["needs_rework"] is True

    r2 = orch.run_independent_verification(
        thread.thread_id, acceptance_spec_hash=spec.content_hash
    )
    assert r2["verdict"] == "fail"
    assert r2["stop_loss_triggered"] is True
    draft = r2["escalation_draft"]
    assert draft is not None
    assert draft["pause_kind"] == "verification_stop_loss"
    assert [opt["option_id"] for opt in draft["options"]] == [
        "unlock_extra_round",
        "takeover_or_pause",
        "abort_delivery",
    ]
    assert any(
        "git diff HEAD -- tests/test_billing.py" in line
        for line in draft["hermes_evidence"]
    )
    orch.shutdown()


def test_default_escalation_resume_bridge_routes_stop_loss_with_orch_run_id_to_hermes(
    tmp_path: Path,
) -> None:
    """Verify build_default_escalation_resume_bridge routes verification_stop_loss to Hermes
    even when packet.run_id points to the backing orch-* run (not a static workflow run)."""
    from olympus.core.global_contracts import EscalationRuling
    from olympus.session.zeus import build_default_escalation_resume_bridge

    repo = _init_git_repo(tmp_path / "bridge-routing-repo")
    olympus_home = tmp_path / "olympus-home"
    provisioner = ProjectProvisioner(olympus_home=olympus_home)
    project = provisioner.register_project(
        name="Bridge Routing",
        slug="bridge-routing",
        root_path=repo,
    ).project
    pstore = RunStore(Path(project.state_dir) / "olympus.db")
    hthread = pstore.get_or_create_hermes_thread(workspace_root=repo)
    orch_run_id = pstore.create_run(
        run_id="orch-stop-loss-route",
        title=f"Hermes orchestration ({hthread.thread_id})",
        workflow_name="hermes_orchestrator",
        workspace_root=str(repo),
    )
    pstore.set_run_status(orch_run_id, RunStatus.AWAITING_HUMAN, actor="hermes", stage="hermes")
    pstore.append_hermes_message(hthread.thread_id, role="user", content="Verify feature")
    assistant_msg = pstore.append_hermes_message(
        hthread.thread_id,
        role="assistant",
        content=(
            "Stop-loss hit.\n"
            '[ESCALATION]{"pause_kind":"verification_stop_loss","category":"blocked",'
            '"risk_tier":"high","artifact_hash":"sha256:receipt2"}[/ESCALATION]'
        ),
    )

    import hashlib

    expected_hash = hashlib.sha256(
        f"{hthread.thread_id}:{assistant_msg.message_id}".encode()
    ).hexdigest()[:16]

    packet = EscalationPacket(
        delegation_id="del-bridge-test",
        zeus_thread_id="zeus-thread-1",
        project_id=project.project_id,
        hermes_thread_id=hthread.thread_id,
        run_id=orch_run_id,
        artifact_hash=expected_hash,
        pause_kind="verification_stop_loss",
        category="blocked",
        risk_tier="high",
        scope="user_inbox",
        status="awaiting_user",
        question_summary="Verification hit 2-round stop-loss.",
    )
    bridge = build_default_escalation_resume_bridge(
        provider=MockLLMProvider(responses=[]),
        config=ZeusConfig(olympus_home=olympus_home, record_only=True),
    )
    res = bridge(
        project,
        packet,
        EscalationRuling(
            escalation_id=packet.escalation_id,
            action="auto_resolve",
            ruling_request_id="req-pause-1",
            selected_option_id="takeover_or_pause",
        ),
    )
    assert res.outcome == "applied"
    assert res.status == "paused"
    assert pstore.get_run(orch_run_id)["status"] == RunStatus.PAUSED

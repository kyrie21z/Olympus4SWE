"""Unit tests for Issue #568: SessionRunner graph.* persistence and pstack projection."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from olympus.core.contracts import (
    InterrogateFinding,
    InterrogateReport,
    RunMode,
    RunStatus,
)
from olympus.core.store import RunStore
from olympus.graph.progress import build_workflow_view
from olympus.harness.driver import (
    ActiveTurnHandle,
    DriverEvent,
    DriverTurnRequest,
    ExecutionDriversConfig,
    TurnOutcome,
)
from olympus.providers.base import LLMResponse, MockLLMProvider
from olympus.session.contracts import SessionStatus
from olympus.session.runner import SessionConfig, SessionRunner
from olympus.stages.craft import _probe_bwrap
from olympus.web.projection import build_run_projection


@pytest.fixture(autouse=True)
def _ci_bwrap_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    if _probe_bwrap() is None:
        if os.environ.get("OLYMPUS_REQUIRE_ISOLATION_TESTS") == "1":
            pytest.fail(
                "OLYMPUS_REQUIRE_ISOLATION_TESTS=1 is set, but bwrap isolation is unavailable"
            )
        monkeypatch.setenv("OLYMPUS_ALLOW_UNSANDBOXED_REPRO", "1")


class _ScriptedDriver:
    name = "scripted"

    def __init__(self, handler: Callable[[DriverTurnRequest], str]) -> None:
        self._handler = handler

    def run_turn(
        self,
        request: DriverTurnRequest,
        *,
        on_event: DriverEvent | None = None,
        on_handle: Callable[[ActiveTurnHandle], None] | None = None,
    ) -> TurnOutcome:
        del on_event, on_handle
        content = self._handler(request)
        return TurnOutcome(
            completed=True,
            stop_reason="completed",
            final_content=content,
            steps_taken=1,
            driver_name=self.name,
        )


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "pricing.py").write_text(
        "def apply_discount(price: int, percent: int) -> int:\n"
        "    return price + (price * percent // 100)\n",
        "utf-8",
    )
    (repo / "test_pricing.py").write_text(
        "import unittest\n"
        "import pricing\n\n"
        "class TestPricing(unittest.TestCase):\n"
        "    def test_zero_discount(self) -> None:\n"
        "        self.assertEqual(pricing.apply_discount(100, 0), 100)\n",
        "utf-8",
    )
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")


def _pipeline_map(proj: dict[str, Any]) -> dict[str, str]:
    return {item["id"]: item["status"] for item in proj["stage_pipeline"]}


def _make_pstack_bugfix_runner(
    *,
    repo: Path,
    state_dir: Path,
    driver_handler: Callable[[DriverTurnRequest], str],
    review_responses: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> SessionRunner:
    driver = _ScriptedDriver(driver_handler)
    monkeypatch.setattr(
        "olympus.session.runner.default_driver_factories",
        lambda **_kwargs: {"scripted": lambda: driver},
    )
    return SessionRunner(
        SessionConfig(
            workspace_root=repo,
            state_dir=state_dir,
            workflow="pstack_bugfix",
            execution_drivers=ExecutionDriversConfig.resolve(
                stage_driver="auto",
                worker_driver="scripted",
                reviewer_driver="auto",
            ),
            provider_builder=lambda **_kwargs: MockLLMProvider(
                [LLMResponse(content=item) for item in review_responses]
            ),
        )
    )


def test_session_runner_emits_graph_lifecycle_events_and_projects_pstack_bugfix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)

    def _build_action(req: DriverTurnRequest) -> str:
        (req.workspace_path / "pricing.py").write_text(
            "def apply_discount(price: int, percent: int) -> int:\n"
            "    return price - (price * percent // 100)\n",
            "utf-8",
        )
        (req.workspace_path / "test_pricing.py").write_text(
            "import unittest\n"
            "import pricing\n\n"
            "class TestPricing(unittest.TestCase):\n"
            "    def test_zero_discount(self) -> None:\n"
            "        self.assertEqual(pricing.apply_discount(100, 0), 100)\n\n"
            "    def test_discount_reduces_price(self) -> None:\n"
            "        self.assertEqual(pricing.apply_discount(100, 20), 80)\n",
            "utf-8",
        )
        return "Fixed discount calculation."

    clean_review = InterrogateReport(
        verdict="pass",
        findings=[],
        summary="Fix verified.",
    ).model_dump_json()

    runner = _make_pstack_bugfix_runner(
        repo=repo,
        state_dir=tmp_path / "state",
        driver_handler=_build_action,
        review_responses=[clean_review],
        monkeypatch=monkeypatch,
    )

    envelope = runner.start(
        goal="Fix discount sign error",
        metadata={"verification_commands": [f"{sys.executable} -m unittest test_pricing.py"]},
    )
    assert envelope.status == SessionStatus.COMPLETED
    assert envelope.run_id is not None

    events = runner.store.list_events(envelope.run_id)
    graph_events = [ev for ev in events if ev.stage == "graph"]
    graph_types = [ev.event_type for ev in graph_events]
    assert "graph.started" in graph_types
    assert "graph.finished" in graph_types
    started_nodes = [
        ev.payload.get("node") for ev in graph_events if ev.event_type == "graph.node_started"
    ]
    finished_nodes = [
        ev.payload.get("node") for ev in graph_events if ev.event_type == "graph.node_finished"
    ]
    assert started_nodes == ["build", "interrogate", "verify_surface"]
    assert finished_nodes == ["build", "interrogate", "verify_surface"]

    proj = build_run_projection(runner.store, repo, envelope.run_id)
    assert proj["workflow"]["node_statuses"] == {
        "build": "completed",
        "interrogate": "completed",
        "verify_surface": "completed",
    }
    assert proj["workflow"]["finished"] is True
    assert _pipeline_map(proj) == {
        "align": "skipped",
        "design": "skipped",
        "plan": "skipped",
        "execute": "done",
        "verify": "done",
    }


def test_session_runner_emits_graph_paused_on_pstack_verify_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)

    def _incomplete_build(req: DriverTurnRequest) -> str:
        (req.workspace_path / "pricing.py").write_text(
            "def apply_discount(price: int, percent: int) -> int:\n"
            "    return price + 1 if percent else price\n",
            "utf-8",
        )
        (req.workspace_path / "test_pricing.py").write_text(
            "import unittest\n"
            "import pricing\n\n"
            "class TestPricing(unittest.TestCase):\n"
            "    def test_discount_reduces_price(self) -> None:\n"
            "        self.assertEqual(pricing.apply_discount(100, 20), 80)\n",
            "utf-8",
        )
        return "Incomplete fix."

    repro_cmd = f"{sys.executable} -m unittest test_pricing.py"
    finding_review = InterrogateReport(
        verdict="findings",
        findings=[
            InterrogateFinding(
                severity="important",
                file_path="pricing.py",
                claim="apply_discount still adds instead of subtracting discount",
                repro_command=repro_cmd,
            )
        ],
        summary="Run-proven regression.",
    ).model_dump_json()
    clean_review = InterrogateReport(
        verdict="pass",
        findings=[],
        summary="No further findings.",
    ).model_dump_json()

    runner = _make_pstack_bugfix_runner(
        repo=repo,
        state_dir=tmp_path / "state",
        driver_handler=_incomplete_build,
        review_responses=[finding_review, clean_review],
        monkeypatch=monkeypatch,
    )

    envelope = runner.start(
        goal="Fix discount sign error",
    )
    assert envelope.status == SessionStatus.NEEDS_INPUT
    assert envelope.run_id is not None

    events = runner.store.list_events(envelope.run_id)
    paused_events = [ev for ev in events if ev.event_type == "graph.paused"]
    assert paused_events
    assert paused_events[-1].payload["node"] == "verify_surface"

    proj = build_run_projection(runner.store, repo, envelope.run_id)
    assert proj["workflow"]["node_statuses"] == {
        "build": "completed",
        "interrogate": "completed",
        "verify_surface": "paused",
    }
    assert _pipeline_map(proj) == {
        "align": "skipped",
        "design": "skipped",
        "plan": "skipped",
        "execute": "done",
        "verify": "blocked",
    }


def test_session_runner_emits_graph_failed_and_observer_swallows_store_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)

    def _boom(_req: DriverTurnRequest) -> str:
        raise RuntimeError("driver crashed unexpectedly")

    runner = _make_pstack_bugfix_runner(
        repo=repo,
        state_dir=tmp_path / "state",
        driver_handler=_boom,
        review_responses=[],
        monkeypatch=monkeypatch,
    )

    envelope = runner.start(goal="Trigger crash during build")
    assert envelope.status == SessionStatus.FAILED
    assert envelope.run_id is not None

    events = runner.store.list_events(envelope.run_id)
    failed_events = [ev for ev in events if ev.event_type == "graph.failed"]
    assert failed_events
    assert failed_events[-1].payload["node"] == "build"
    assert "driver crashed unexpectedly" in failed_events[-1].payload["error"]

    proj = build_run_projection(runner.store, repo, envelope.run_id)
    assert proj["workflow"]["node_statuses"]["build"] == "failed"
    assert _pipeline_map(proj) == {
        "align": "skipped",
        "design": "skipped",
        "plan": "skipped",
        "execute": "blocked",
        "verify": "pending",
    }

    # Best-effort observer safety: append_event raising must never crash the callback.
    run_id = envelope.run_id
    observer = runner._graph_observer(run_id)

    def _failing_append(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("transient sqlite error")

    monkeypatch.setattr(runner.store, "append_event", _failing_append)
    observer("node_started", {"node": "build"})


def test_historical_craft_only_pstack_bugfix_reconciliation_and_stage_pipeline(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    store = RunStore(tmp_path / "olympus.sqlite")

    # 1. Running: build completed via next dispatch, interrogate currently running
    running_id = store.create_run(
        title="Legacy running bugfix",
        mode=RunMode.EXECUTION,
        workflow_name="pstack_bugfix",
        workspace_root=repo,
    )
    store.set_run_status(running_id, RunStatus.RUNNING, actor="session", stage="session")
    store.append_event(
        run_id=running_id,
        stage="session",
        event_type="session.started",
        actor="session",
        payload={},
    )
    store.append_event(
        run_id=running_id,
        stage="craft",
        event_type="craft.role_dispatched",
        actor="craft:hephaestus",
        payload={"node": "build", "role": "hephaestus"},
    )
    store.append_event(
        run_id=running_id,
        stage="craft",
        event_type="craft.role_dispatched",
        actor="craft:momus",
        payload={"node": "interrogate", "role": "momus"},
    )
    running_proj = build_run_projection(store, repo, running_id)
    assert running_proj["workflow"]["node_statuses"] == {
        "build": "completed",
        "interrogate": "running",
        "verify_surface": "pending",
    }
    assert running_proj["workflow"]["current_node"] == "interrogate"
    assert _pipeline_map(running_proj) == {
        "align": "skipped",
        "design": "skipped",
        "plan": "skipped",
        "execute": "active",
        "verify": "pending",
    }

    # 2. Paused on verify_surface failure (craft.* only, no graph.* events)
    paused_id = store.create_run(
        title="Legacy paused bugfix",
        mode=RunMode.EXECUTION,
        workflow_name="pstack_bugfix",
        workspace_root=repo,
    )
    store.set_run_status(paused_id, RunStatus.AWAITING_HUMAN, actor="session", stage="session")
    store.append_event(
        run_id=paused_id,
        stage="craft",
        event_type="craft.build_completed",
        actor="hephaestus",
        payload={"changed_paths": ["pricing.py"]},
    )
    store.append_event(
        run_id=paused_id,
        stage="craft",
        event_type="craft.interrogate_recorded",
        actor="momus",
        payload={"verdict": "pass"},
    )
    store.append_event(
        run_id=paused_id,
        stage="craft",
        event_type="craft.verify_recorded",
        actor="argus",
        payload={"passed": False, "degraded": False, "summary": "unit test failed"},
    )
    paused_proj = build_run_projection(store, repo, paused_id)
    assert paused_proj["workflow"]["node_statuses"] == {
        "build": "completed",
        "interrogate": "completed",
        "verify_surface": "paused",
    }
    assert paused_proj["workflow"]["paused"]["node"] == "verify_surface"
    assert _pipeline_map(paused_proj) == {
        "align": "skipped",
        "design": "skipped",
        "plan": "skipped",
        "execute": "done",
        "verify": "blocked",
    }

    # 3. Failed on verify_surface failure
    failed_id = store.create_run(
        title="Legacy failed bugfix",
        mode=RunMode.EXECUTION,
        workflow_name="pstack_bugfix",
        workspace_root=repo,
    )
    store.set_run_status(failed_id, RunStatus.FAILED, actor="session", stage="session")
    store.append_event(
        run_id=failed_id,
        stage="craft",
        event_type="craft.build_completed",
        actor="hephaestus",
        payload={"changed_paths": ["pricing.py"]},
    )
    store.append_event(
        run_id=failed_id,
        stage="craft",
        event_type="craft.interrogate_recorded",
        actor="momus",
        payload={"verdict": "pass"},
    )
    store.append_event(
        run_id=failed_id,
        stage="craft",
        event_type="craft.verify_recorded",
        actor="argus",
        payload={"passed": False, "degraded": False, "summary": "verify crashed"},
    )
    failed_proj = build_run_projection(store, repo, failed_id)
    assert failed_proj["workflow"]["node_statuses"] == {
        "build": "completed",
        "interrogate": "completed",
        "verify_surface": "failed",
    }
    assert failed_proj["workflow"]["failed_node"] == "verify_surface"
    assert _pipeline_map(failed_proj) == {
        "align": "skipped",
        "design": "skipped",
        "plan": "skipped",
        "execute": "done",
        "verify": "blocked",
    }

    # 4. Completed with degraded=True verification (legacy run like run-4039b80b7745)
    done_id = store.create_run(
        title="Legacy completed bugfix",
        mode=RunMode.EXECUTION,
        workflow_name="pstack_bugfix",
        workspace_root=repo,
    )
    store.append_event(
        run_id=done_id, stage="session", event_type="session.started", actor="session", payload={}
    )
    store.append_event(
        run_id=done_id,
        stage="craft",
        event_type="craft.role_dispatched",
        actor="craft:hephaestus",
        payload={"node": "build"},
    )
    store.append_event(
        run_id=done_id,
        stage="craft",
        event_type="craft.build_completed",
        actor="hephaestus",
        payload={"changed_paths": ["pricing.py"]},
    )
    store.append_event(
        run_id=done_id,
        stage="craft",
        event_type="craft.interrogate_recorded",
        actor="momus",
        payload={"verdict": "pass"},
    )
    store.append_event(
        run_id=done_id,
        stage="craft",
        event_type="craft.verify_recorded",
        actor="argus",
        payload={"passed": False, "degraded": True},
    )
    store.append_event(
        run_id=done_id, stage="session", event_type="session.completed", actor="session", payload={}
    )
    store.set_run_status(done_id, RunStatus.COMPLETED, actor="session", stage="session")

    done_proj = build_run_projection(store, repo, done_id)
    assert done_proj["workflow"]["node_statuses"] == {
        "build": "completed",
        "interrogate": "completed",
        "verify_surface": "completed",
    }
    assert _pipeline_map(done_proj) == {
        "align": "skipped",
        "design": "skipped",
        "plan": "skipped",
        "execute": "done",
        "verify": "done",
    }

    # 5. Completed linear pstack_bugfix with minimal events never leaves nodes pending
    minimal_id = store.create_run(
        title="Legacy minimal completed bugfix",
        mode=RunMode.EXECUTION,
        workflow_name="pstack_bugfix",
        workspace_root=repo,
    )
    store.append_event(
        run_id=minimal_id,
        stage="session",
        event_type="session.started",
        actor="session",
        payload={},
    )
    store.append_event(
        run_id=minimal_id,
        stage="craft",
        event_type="craft.role_dispatched",
        actor="craft:hephaestus",
        payload={"node": "build"},
    )
    store.append_event(
        run_id=minimal_id,
        stage="session",
        event_type="session.completed",
        actor="session",
        payload={},
    )
    store.set_run_status(minimal_id, RunStatus.COMPLETED, actor="session", stage="session")

    minimal_proj = build_run_projection(store, repo, minimal_id)
    assert minimal_proj["workflow"]["node_statuses"] == {
        "build": "completed",
        "interrogate": "completed",
        "verify_surface": "completed",
    }
    assert _pipeline_map(minimal_proj) == {
        "align": "skipped",
        "design": "skipped",
        "plan": "skipped",
        "execute": "done",
        "verify": "done",
    }


def test_historical_other_pstack_and_investigate_workflows_projection(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    store = RunStore(tmp_path / "olympus.sqlite")

    # pstack_craft
    craft_id = store.create_run(
        title="Legacy craft",
        mode=RunMode.EXECUTION,
        workflow_name="pstack_craft",
        workspace_root=repo,
    )
    for event_type, payload in [
        ("craft.evidence_recorded", {}),
        ("craft.architect_recorded", {}),
        ("craft.build_completed", {}),
        ("craft.hygiene_completed", {}),
        ("craft.interrogate_recorded", {"verdict": "pass"}),
        ("craft.verify_recorded", {"passed": True, "degraded": False}),
    ]:
        store.append_event(
            run_id=craft_id, stage="craft", event_type=event_type, actor="craft", payload=payload
        )
    store.set_run_status(craft_id, RunStatus.COMPLETED, actor="session", stage="session")
    craft_proj = build_run_projection(store, repo, craft_id)
    assert all(st == "completed" for st in craft_proj["workflow"]["node_statuses"].values())
    assert _pipeline_map(craft_proj) == {
        "align": "done",
        "design": "done",
        "plan": "skipped",
        "execute": "done",
        "verify": "done",
    }

    # pstack_arena
    arena_id = store.create_run(
        title="Legacy arena",
        mode=RunMode.EXECUTION,
        workflow_name="pstack_arena",
        workspace_root=repo,
    )
    for event_type, payload in [
        ("craft.evidence_recorded", {}),
        ("arena.started", {}),
        ("arena.grafted", {}),
        ("craft.hygiene_completed", {}),
        ("craft.verify_recorded", {"passed": True, "degraded": False}),
    ]:
        store.append_event(
            run_id=arena_id, stage="arena", event_type=event_type, actor="arena", payload=payload
        )
    store.set_run_status(arena_id, RunStatus.COMPLETED, actor="session", stage="session")
    arena_proj = build_run_projection(store, repo, arena_id)
    assert arena_proj["workflow"]["node_statuses"] == {
        "explore": "completed",
        "arena_race": "completed",
        "hygiene": "completed",
        "verify_surface": "completed",
    }
    assert _pipeline_map(arena_proj) == {
        "align": "done",
        "design": "skipped",
        "plan": "skipped",
        "execute": "done",
        "verify": "done",
    }

    # pstack_hillclimb
    hc_id = store.create_run(
        title="Legacy hillclimb",
        mode=RunMode.EXECUTION,
        workflow_name="pstack_hillclimb",
        workspace_root=repo,
    )
    for event_type, payload in [
        ("craft.evidence_recorded", {}),
        ("hillclimb.role_dispatched", {"node": "hillclimb"}),
        ("hillclimb.completed", {}),
        ("craft.verify_recorded", {"passed": True, "degraded": False}),
    ]:
        store.append_event(
            run_id=hc_id,
            stage="hillclimb",
            event_type=event_type,
            actor="hillclimb",
            payload=payload,
        )
    store.set_run_status(hc_id, RunStatus.COMPLETED, actor="session", stage="session")
    hc_proj = build_run_projection(store, repo, hc_id)
    assert hc_proj["workflow"]["node_statuses"] == {
        "explore": "completed",
        "hillclimb": "completed",
        "verify_surface": "completed",
    }
    assert _pipeline_map(hc_proj) == {
        "align": "done",
        "design": "skipped",
        "plan": "skipped",
        "execute": "done",
        "verify": "done",
    }

    # investigate
    inv_id = store.create_run(
        title="Legacy investigate",
        mode=RunMode.EXECUTION,
        workflow_name="investigate",
        workspace_root=repo,
    )
    store.append_event(
        run_id=inv_id,
        stage="craft",
        event_type="craft.investigation_report_recorded",
        actor="prometheus",
        payload={},
    )
    store.set_run_status(inv_id, RunStatus.COMPLETED, actor="session", stage="session")
    inv_proj = build_run_projection(store, repo, inv_id)
    assert inv_proj["workflow"]["node_statuses"] == {"explore": "completed"}
    assert _pipeline_map(inv_proj) == {
        "align": "done",
        "design": "skipped",
        "plan": "skipped",
        "execute": "skipped",
        "verify": "skipped",
    }

    # direct_agent
    direct_id = store.create_run(
        title="Legacy direct turn",
        mode=RunMode.EXECUTION,
        workflow_name="direct_agent",
        workspace_root=repo,
    )
    store.append_event(
        run_id=direct_id,
        stage="craft",
        event_type="craft.build_completed",
        actor="hephaestus",
        payload={"direct_mode": "general"},
    )
    store.set_run_status(direct_id, RunStatus.COMPLETED, actor="session", stage="session")
    direct_proj = build_run_projection(store, repo, direct_id)
    assert direct_proj["workflow"]["node_statuses"] == {"direct_turn": "completed"}
    assert _pipeline_map(direct_proj) == {
        "align": "skipped",
        "design": "skipped",
        "plan": "skipped",
        "execute": "done",
        "verify": "skipped",
    }


def test_sdlc_and_blueprint_without_artifacts_keep_pending_stage_pipeline(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    store = RunStore(tmp_path / "olympus.sqlite")

    for wf_name in ("product_blueprint", "full_sdlc_tdd", "repo_fast_patch"):
        run_id = store.create_run(
            title=f"Fresh {wf_name}",
            mode=RunMode.EXECUTION,
            workflow_name=wf_name,
            workspace_root=repo,
        )
        proj = build_run_projection(store, repo, run_id)
        assert _pipeline_map(proj) == {
            "align": "pending",
            "design": "pending",
            "plan": "pending",
            "execute": "pending",
            "verify": "pending",
        }
        view = build_workflow_view(wf_name, store.list_events(run_id), RunStatus.CREATED)
        assert all(status == "pending" for status in view["node_statuses"].values())


def test_session_graph_events_not_misclassified_as_supervised_or_orphan_killed(
    tmp_path: Path,
) -> None:
    """F1: SessionRunner stage='graph', actor='session' events must not look Web-supervised."""
    from olympus.core.contracts import GoalSpec
    from olympus.web.supervisor import RunSupervisor

    repo = tmp_path / "repo"
    repo.mkdir()
    store = RunStore(tmp_path / "olympus.sqlite")
    supervisor = RunSupervisor(store=store, workspace_root=repo)

    spec = GoalSpec.model_validate(
        {
            "spec_id": "spec-f1",
            "version": 1,
            "goal": "Harden supervisor ownership boundary",
            "deliverable_kind": "library",
            "observable_surfaces": ["CLI"],
            "actors": ["operator"],
            "test_seams": ["is_supervised"],
            "requirements": [
                {
                    "id": "R1",
                    "description": "Do not kill session-owned runs",
                    "actor": "operator",
                    "ears_criteria": [
                        {
                            "id": "R1-C1",
                            "pattern": "ubiquitous",
                            "outcome": "keep active session runs running",
                        }
                    ],
                }
            ],
        }
    )

    def _seed_active_run(title: str, *, actor: str) -> str:
        run_id = store.create_run(
            title=title,
            mode=RunMode.EXECUTION,
            workflow_name="pstack_bugfix",
            workspace_root=repo,
        )
        store.save_spec(run_id, spec)
        store.append_event(
            run_id=run_id,
            stage="align",
            event_type="spec.clarification_note",
            actor="human",
            payload={"spec_id": spec.spec_id, "feedback": "Keep CLI runs untouched"},
        )
        store.append_event(
            run_id=run_id,
            stage="graph",
            event_type="graph.started",
            actor=actor,
            payload={"graph": "pstack_bugfix", "start_from": None},
        )
        store.append_event(
            run_id=run_id,
            stage="graph",
            event_type="graph.node_started",
            actor=actor,
            payload={"node": "build"},
        )
        store.set_run_status(run_id, RunStatus.RUNNING, actor=actor, stage="graph")
        return run_id

    session_run_id = _seed_active_run("Session-owned CLI run", actor="session")
    web_run_id = _seed_active_run("Web-supervised run", actor="supervisor")
    legacy_graph_run_id = _seed_active_run("Legacy graph actor fixture", actor="graph")

    assert supervisor.is_supervised(session_run_id) is False
    assert supervisor.is_supervised(web_run_id) is True
    assert supervisor.is_supervised(legacy_graph_run_id) is True

    session_proj = build_run_projection(store, repo, session_run_id)
    web_proj = build_run_projection(store, repo, web_run_id)
    legacy_proj = build_run_projection(store, repo, legacy_graph_run_id)
    assert session_proj["pending_resynthesis"] is False
    assert web_proj["pending_resynthesis"] is True
    assert legacy_proj["pending_resynthesis"] is True

    recovered = supervisor.recover_orphaned_runs()
    assert session_run_id not in recovered
    assert web_run_id in recovered
    assert legacy_graph_run_id in recovered

    assert store.get_run(session_run_id)["status"] == RunStatus.RUNNING
    assert all(
        ev.event_type != "graph.failed" for ev in store.list_events(session_run_id)
    )
    assert store.get_run(web_run_id)["status"] == RunStatus.FAILED
    assert store.get_run(legacy_graph_run_id)["status"] == RunStatus.FAILED


def test_domain_workflow_completion_preserves_skipped_on_conditional_branch(
    tmp_path: Path,
) -> None:
    """F2: Branching domain completion backfills mandatory nodes, not untaken branches."""
    from olympus.graph.loader import (
        WorkflowDefinition,
        WorkflowEdgeDef,
        WorkflowNodeDef,
        WorkflowRouterDef,
    )

    repo = tmp_path / "repo"
    repo.mkdir()
    store = RunStore(tmp_path / "olympus.sqlite")

    branching_def = WorkflowDefinition(
        name="branching_craft",
        family="pstack",
        nodes=[
            WorkflowNodeDef(name="explore", type="explore_reproduce"),
            WorkflowNodeDef(name="build", type="build_direct"),
            WorkflowNodeDef(name="arena_race", type="arena_race"),
            WorkflowNodeDef(name="hygiene", type="hygiene_pass"),
            WorkflowNodeDef(name="verify_surface", type="verify_surface"),
        ],
        edges=[
            WorkflowEdgeDef(source="START", target="explore"),
            WorkflowEdgeDef(source="build", target="hygiene"),
            WorkflowEdgeDef(source="hygiene", target="verify_surface"),
            WorkflowEdgeDef(source="arena_race", target="verify_surface"),
            WorkflowEdgeDef(source="verify_surface", target="END"),
        ],
        routers=[
            WorkflowRouterDef(
                at="explore",
                key="route",
                default="build",
                rules={"build": "build", "arena": "arena_race"},
            )
        ],
    )

    run_id = store.create_run(
        title="Conditional branching domain workflow",
        mode=RunMode.EXECUTION,
        workflow_name="branching_craft",
        workspace_root=repo,
    )
    for event_type, payload in [
        ("craft.evidence_recorded", {}),
        ("craft.build_completed", {"node": "build"}),
        ("craft.verify_recorded", {"passed": True, "degraded": False}),
    ]:
        store.append_event(
            run_id=run_id,
            stage="craft",
            event_type=event_type,
            actor="hephaestus",
            payload=payload,
        )
    store.set_run_status(run_id, RunStatus.COMPLETED, actor="session", stage="session")

    view = build_workflow_view(
        "branching_craft",
        store.list_events(run_id),
        RunStatus.COMPLETED,
        definition=branching_def,
    )
    assert view["node_statuses"] == {
        "explore": "completed",
        "build": "completed",
        "hygiene": "completed",
        "verify_surface": "completed",
        "arena_race": "skipped",
    }

    shortcut_def = WorkflowDefinition(
        name="shortcut_craft",
        family="pstack",
        nodes=[
            WorkflowNodeDef(name="explore", type="explore_reproduce"),
            WorkflowNodeDef(name="architect", type="architect_sketch"),
            WorkflowNodeDef(name="build", type="build_direct"),
            WorkflowNodeDef(name="verify_surface", type="verify_surface"),
        ],
        edges=[
            WorkflowEdgeDef(source="START", target="explore"),
            WorkflowEdgeDef(source="architect", target="build"),
            WorkflowEdgeDef(source="build", target="verify_surface"),
            WorkflowEdgeDef(source="verify_surface", target="END"),
        ],
        routers=[
            WorkflowRouterDef(
                at="explore",
                key="route",
                default="architect",
                rules={"direct": "build", "sketch": "architect"},
            )
        ],
    )
    shortcut_run = store.create_run(
        title="Shortcut bypass domain workflow",
        mode=RunMode.EXECUTION,
        workflow_name="shortcut_craft",
        workspace_root=repo,
    )
    for event_type, payload in [
        ("craft.evidence_recorded", {}),
        ("craft.build_completed", {"node": "build"}),
        ("craft.verify_recorded", {"passed": True, "degraded": False}),
    ]:
        store.append_event(
            run_id=shortcut_run,
            stage="craft",
            event_type=event_type,
            actor="hephaestus",
            payload=payload,
        )
    store.set_run_status(shortcut_run, RunStatus.COMPLETED, actor="session", stage="session")

    shortcut_view = build_workflow_view(
        "shortcut_craft",
        store.list_events(shortcut_run),
        RunStatus.COMPLETED,
        definition=shortcut_def,
    )
    assert shortcut_view["node_statuses"] == {
        "explore": "completed",
        "architect": "skipped",
        "build": "completed",
        "verify_surface": "completed",
    }


def test_rollback_reentry_resets_downstream_nodes_to_pending(tmp_path: Path) -> None:
    """F3: Rollback re-entry from verify_surface paused -> build resets downstream to pending."""
    repo = tmp_path / "repo"
    repo.mkdir()
    store = RunStore(tmp_path / "olympus.sqlite")

    # 1) Graph-event path: paused at verify_surface, rolled back via graph.started / node_started.
    graph_run = store.create_run(
        title="Graph rollback re-entry",
        mode=RunMode.EXECUTION,
        workflow_name="pstack_craft",
        workspace_root=repo,
    )
    for event_type, payload in [
        ("graph.started", {"graph": "pstack_craft", "start_from": None}),
        ("graph.node_started", {"node": "explore"}),
        ("graph.node_finished", {"node": "explore"}),
        ("graph.node_started", {"node": "architect"}),
        ("graph.node_finished", {"node": "architect"}),
        ("graph.node_started", {"node": "build"}),
        ("graph.node_finished", {"node": "build"}),
        ("graph.node_started", {"node": "hygiene"}),
        ("graph.node_finished", {"node": "hygiene"}),
        ("graph.node_started", {"node": "interrogate"}),
        ("graph.node_finished", {"node": "interrogate"}),
        ("graph.node_started", {"node": "verify_surface"}),
        ("graph.paused", {"node": "verify_surface", "reason": "verify_failed"}),
        ("graph.started", {"graph": "pstack_craft", "start_from": "build"}),
    ]:
        store.append_event(
            run_id=graph_run,
            stage="graph",
            event_type=event_type,
            actor="session",
            payload=payload,
        )

    after_start = build_workflow_view(
        "pstack_craft",
        store.list_events(graph_run),
        RunStatus.RUNNING,
    )
    assert after_start["node_statuses"]["explore"] == "completed"
    assert after_start["node_statuses"]["architect"] == "completed"
    assert after_start["node_statuses"]["hygiene"] == "pending"
    assert after_start["node_statuses"]["interrogate"] == "pending"
    assert after_start["node_statuses"]["verify_surface"] == "pending"
    assert after_start["paused"] is None

    store.append_event(
        run_id=graph_run,
        stage="graph",
        event_type="graph.node_started",
        actor="session",
        payload={"node": "build"},
    )
    after_reenter = build_workflow_view(
        "pstack_craft",
        store.list_events(graph_run),
        RunStatus.RUNNING,
    )
    assert after_reenter["node_statuses"] == {
        "explore": "completed",
        "architect": "completed",
        "build": "running",
        "hygiene": "pending",
        "interrogate": "pending",
        "verify_surface": "pending",
    }
    assert after_reenter["current_node"] == "build"
    assert after_reenter["paused"] is None

    # 2) Domain-event fallback path: craft.recovery_reset + re-entry into build.
    domain_run = store.create_run(
        title="Domain rollback via craft.recovery_reset",
        mode=RunMode.EXECUTION,
        workflow_name="pstack_craft",
        workspace_root=repo,
    )
    for stage, event_type, payload in [
        ("craft", "craft.evidence_recorded", {}),
        ("craft", "craft.architect_recorded", {}),
        ("craft", "craft.build_completed", {"node": "build"}),
        ("craft", "craft.hygiene_completed", {"node": "hygiene"}),
        ("craft", "craft.interrogate_recorded", {"node": "interrogate"}),
        ("craft", "craft.verify_recorded", {"passed": False, "degraded": False}),
        ("session", "session.paused", {"node": "verify_surface", "reason": "verify_failed"}),
        ("craft", "craft.recovery_reset", {"hint": "retry fix", "paused_node": "verify_surface"}),
    ]:
        store.append_event(
            run_id=domain_run,
            stage=stage,
            event_type=event_type,
            actor="session",
            payload=payload,
        )

    reset_view = build_workflow_view(
        "pstack_craft",
        store.list_events(domain_run),
        RunStatus.RUNNING,
    )
    assert reset_view["node_statuses"] == {
        "explore": "completed",
        "architect": "completed",
        "build": "pending",
        "hygiene": "pending",
        "interrogate": "pending",
        "verify_surface": "pending",
    }
    assert reset_view["paused"] is None
    assert reset_view["failed_node"] is None

    # Re-entering build via a progress event after completion must mark build running
    # and reset downstream nodes (verifying != "running" guard).
    store.append_event(
        run_id=domain_run,
        stage="craft",
        event_type="craft.build_completed",
        actor="hephaestus",
        payload={"node": "build"},
    )
    store.append_event(
        run_id=domain_run,
        stage="craft",
        event_type="craft.interrogate_recorded",
        actor="momus",
        payload={"node": "interrogate"},
    )
    store.append_event(
        run_id=domain_run,
        stage="craft",
        event_type="craft.red_test_recorded",
        actor="hephaestus",
        payload={"node": "build"},
    )
    reentered_domain_view = build_workflow_view(
        "pstack_craft",
        store.list_events(domain_run),
        RunStatus.RUNNING,
    )
    assert reentered_domain_view["node_statuses"] == {
        "explore": "completed",
        "architect": "completed",
        "build": "running",
        "hygiene": "pending",
        "interrogate": "pending",
        "verify_surface": "pending",
    }
    assert reentered_domain_view["current_node"] == "build"


def test_interwave_exception_and_external_cancel_pause_guard_graph_failed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F4: Inter-wave errors must not fail completed nodes; PAUSED/CANCELLED skips graph.failed."""
    repo = tmp_path / "repo"
    _init_repo(repo)

    # 1) Inter-wave exception after build finishes must not mark build as failed.
    runner = _make_pstack_bugfix_runner(
        repo=repo,
        state_dir=tmp_path / "state-interwave",
        driver_handler=lambda _req: "noop",
        review_responses=[],
        monkeypatch=monkeypatch,
    )

    def _interwave_boom(
        _graph: Any,
        _state: dict[str, Any],
        *,
        observer: Callable[[str, dict[str, Any]], None] | None = None,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        assert observer is not None
        observer("graph_started", {"graph": "pstack_bugfix", "start_from": None})
        observer("node_started", {"node": "build", "kind": "stage"})
        observer("node_finished", {"node": "build", "updated_keys": []})
        raise RuntimeError("inter-wave router exploded")

    monkeypatch.setattr("olympus.session.runner.run_graph", _interwave_boom)
    envelope = runner.start(goal="Trigger inter-wave exception")
    assert envelope.status == SessionStatus.FAILED
    assert envelope.run_id is not None

    events = runner.store.list_events(envelope.run_id)
    failed_events = [ev for ev in events if ev.event_type == "graph.failed"]
    assert len(failed_events) == 1
    assert "node" not in failed_events[0].payload

    view = build_workflow_view("pstack_bugfix", events, RunStatus.FAILED)
    assert view["node_statuses"]["build"] == "completed"
    assert view["node_statuses"]["interrogate"] == "pending"
    assert view["failed_node"] is None
    assert view["last_error"] == "inter-wave router exploded"

    # Also verify _graph_observer resets last_started_node on node_paused.
    last_started: list[str | None] = [None]
    obs = runner._graph_observer(envelope.run_id, last_started_node=last_started)
    obs("node_started", {"node": "interrogate"})
    assert last_started == ["interrogate"]
    obs("node_paused", {"node": "interrogate", "reason": "blocked"})
    assert last_started == [None]

    # 2) Externally PAUSED or CANCELLED runs must NOT emit bogus graph.failed.
    for external_status in (RunStatus.PAUSED, RunStatus.CANCELLED):
        ext_runner = _make_pstack_bugfix_runner(
            repo=repo,
            state_dir=tmp_path / f"state-{external_status.value}",
            driver_handler=lambda _req: "noop",
            review_responses=[],
            monkeypatch=monkeypatch,
        )

        def _external_interrupt(
            _graph: Any,
            state: dict[str, Any],
            *,
            observer: Callable[[str, dict[str, Any]], None] | None = None,
            _status: RunStatus = external_status,
            _store: RunStore = ext_runner.store,
            **_kwargs: Any,
        ) -> dict[str, Any]:
            assert observer is not None
            run_id = str(state["run_id"])
            observer("graph_started", {"graph": "pstack_bugfix", "start_from": None})
            observer("node_started", {"node": "build", "kind": "stage"})
            _store.set_run_status(run_id, _status, actor="human", stage="session")
            raise RuntimeError(f"interrupted by {_status.value}")

        monkeypatch.setattr("olympus.session.runner.run_graph", _external_interrupt)
        ext_env = ext_runner.start(goal=f"Trigger external {external_status.value}")
        assert ext_env.run_id is not None
        ext_events = ext_runner.store.list_events(ext_env.run_id)
        assert not any(ev.event_type == "graph.failed" for ev in ext_events)
        assert ext_runner.store.get_run(ext_env.run_id)["status"] == external_status

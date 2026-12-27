"""API, projection, SSE, and OpenAPI integration tests for PR 3 deliberation commands."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import olympus.core.contracts as c
import olympus.providers.base as pb
from olympus.core.control import RunControl
from olympus.core.store import RunStore
from olympus.stages.align import _fuse_deliberation_into_spec
from olympus.stages.deliberation import DeliberationStage
from olympus.web.server import AriadneApp, create_fastapi_app
from olympus.web.supervisor import RunSupervisor


def _confirmed_spec() -> c.GoalSpec:
    crit = c.AcceptanceCriterion(
        id="AC-1",
        pattern=c.EarsPattern.EVENT_DRIVEN,
        condition="a user submits GET /api/items",
        outcome="return HTTP 200 with paginated items",
    )
    req = c.RequirementItem(
        id="R1", actor="reader", description="List catalog items", ears_criteria=[crit]
    )
    return c.GoalSpec(
        spec_id="spec-web-s2",
        goal="Build a modular item catalog service",
        deliverable_kind=c.DeliverableKind.REST_API,
        observable_surfaces=["HTTP API"],
        actors=["reader"],
        test_seams=["GET /api/items"],
        requirements=[req],
        out_of_scope=["billing"],
        status=c.SpecStatus.AWAITING_HUMAN,
    )


def _design_payload(spec: c.GoalSpec) -> dict[str, Any]:
    return {
        "architecture_summary": "Catalog module serves paginated items over GET /api/items.",
        "shared_invariants": [
            {
                "id": "INV-1",
                "category": "error_envelope",
                "rule": "Return structured JSON errors with request id.",
                "applies_to": ["M1"],
            }
        ],
        "modules": [
            {
                "id": "M1",
                "name": "Catalog",
                "responsibility": "Serve paginated catalog items via GET /api/items",
                "requirement_refs": ["R1"],
                "target_paths": ["src/app.py", "src/pagination.py"],
            }
        ],
        "interfaces": [
            {
                "id": "IF-1",
                "provider_module_id": "M1",
                "consumer_module_ids": [],
                "signature": "GET /api/items?cursor=",
                "input_schema": [{"name": "cursor", "type_expr": "str | None", "required": False}],
                "output_schema": [{"name": "items", "type_expr": "list[dict]"}],
                "data_entity_refs": ["CatalogItem"],
                "error_cases": ["400 invalid cursor"],
            }
        ],
        "data_models": [{"name": "CatalogItem", "owner_module_id": "M1", "fields": ["id: str"]}],
        "execution_strategy": "serial_handoff",
        "strategy_rationale": "Single deep module avoids speculative adapters cleanly.",
        "design_tradeoffs": [
            {
                "impact": "existing_system",
                "choice": "Single catalog module (opt-1)",
                "cost": "Rejected failure_first retry isolation module",
            }
        ],
        "spec_id": spec.spec_id,
        "spec_hash": spec.content_hash,
    }


def _option_payload(
    oid: str, axis: str, paths: list[str], seams: list[str], *, custom: str | None = None
) -> dict[str, Any]:
    return {
        "option_id": oid,
        "constraint_axis": axis,
        "custom_constraint": custom,
        "summary": f"{axis} route on {', '.join(paths)}",
        "target_paths": paths,
        "key_seams": seams,
        "assumptions": [f"{oid} keeps SQLite storage"],
        "tradeoffs": [f"{axis} tradeoffs"],
        "estimated_blast_radius": "small" if axis == "minimal_diff" else "medium",
    }


def _scripted_responder(spec_seed: c.GoalSpec) -> pb.MockResponder:
    def _respond(msgs: Sequence[pb.ChatMessage], *_args: Any, **_kw: Any) -> pb.LLMResponse:
        text = "\n".join(m.content for m in msgs)
        if "Step 1 (Decomposition)" in text:
            return pb.LLMResponse(
                content=json.dumps(
                    {
                        "problem_framing": "Align modular item catalog API contract.",
                        "key_tensions": ["Pagination contract"],
                        "mandates": [
                            {"role": "researcher", "mission": "Check repo contracts"},
                            {"role": "logician", "mission": "Verify pagination invariants"},
                            {"role": "contrarian", "mission": "Flag scope creep"},
                        ],
                    }
                )
            )
        if "Peer Review & Internal Debate" in text:
            role = (
                "researcher"
                if "from_role='researcher'" in text
                else "logician"
                if "from_role='logician'" in text
                else "contrarian"
            )
            peer = "logician" if role != "logician" else "researcher"
            return pb.LLMResponse(
                content=json.dumps(
                    {
                        "messages": [
                            {
                                "message_id": f"m-{role}",
                                "from_role": role,
                                "to_role": peer,
                                "stance": "verify",
                                "claim": "Pagination contract verified.",
                                "reasoning": "Matches GET /api/items.",
                                "suggested_resolution": "Keep paginated GET /api/items.",
                            }
                        ]
                    }
                )
            )
        if "Step 4 (Final Synthesis)" in text:
            return pb.LLMResponse(
                content=json.dumps(
                    {
                        "executive_summary": "Converged on modular item catalog GoalSpec.",
                        "resolved_conflicts": [],
                        "adopted_insights": ["Verified GET /api/items seam"],
                        "spec": spec_seed.model_dump(mode="json"),
                    }
                )
            )
        if "SpecialistReport" in text:
            role = (
                "researcher"
                if "role='researcher'" in text
                else "logician"
                if "role='logician'" in text
                else "contrarian"
            )
            return pb.LLMResponse(
                content=json.dumps(
                    {
                        "role": role,
                        "headline": f"{role} summary",
                        "findings": [],
                        "proposed_requirements": [],
                        "blind_spots_flagged": [],
                    }
                )
            )
        if "Requirements Alignment Architect" in text:
            updated = spec_seed.model_copy(
                update={
                    "goal": "Modular item catalog service (revised)",
                    "minority_notes": [],
                    "constraints": [
                        *spec_seed.constraints,
                        "Cover 400 pagination errors",
                        "Clarify cursor error contract",
                    ],
                }
            )
            return pb.LLMResponse(content=updated.model_dump_json())
        if "CritiqueOutput" in text:
            return pb.LLMResponse(
                content=json.dumps({"notes": [], "choices": [], "code_conflicts": []})
            )
        if "DesignSpec JSON" in text:
            return pb.LLMResponse(content=json.dumps(_design_payload(spec_seed)))
        if "RepoContextBrief JSON" in text:
            return pb.LLMResponse(
                content=json.dumps(
                    {
                        "summary": "Compact API app under src/app.py",
                        "relevant_paths": ["src/app.py"],
                        "key_seams": ["GET /api/items"],
                        "existing_constraints": ["python 3.13"],
                    }
                )
            )
        if "constraint_axis='custom'" in text:
            return pb.LLMResponse(
                content=json.dumps(
                    _option_payload(
                        "opt-4",
                        "custom",
                        ["src/hooks.py"],
                        ["hook:before_list"],
                        custom="Add read hook without schema change",
                    )
                )
            )
        for oid, axis, paths, seams in (
            ("opt-1", "minimal_diff", ["src/app.py"], ["GET /api/items"]),
            ("opt-2", "clean_seam", ["src/service.py"], ["CatalogService"]),
            ("opt-3", "failure_first", ["src/resilience.py"], ["RetryPolicy"]),
        ):
            if f"option_id='{oid}'" in text:
                return pb.LLMResponse(content=json.dumps(_option_payload(oid, axis, paths, seams)))
        if "DeliberationReview JSON" in text:
            if "target_option_id='opt-4'" in text:
                return pb.LLMResponse(
                    content=json.dumps(
                        {
                            "challenges": [
                                {
                                    "challenge_id": "CH-4",
                                    "target_option_id": "opt-4",
                                    "kind": "risk",
                                    "severity": "warning",
                                    "summary": "Hook adds indirection",
                                    "affected_premise": "Zero plugin callers today",
                                }
                            ],
                            "divergences": [],
                        }
                    )
                )
            return pb.LLMResponse(
                content=json.dumps(
                    {
                        "challenges": [
                            {
                                "challenge_id": "CH-1",
                                "target_option_id": "opt-1",
                                "kind": "fact_verification",
                                "severity": "blocking",
                                "summary": "list_items omits pagination",
                                "evidence_refs": ["src/app.py:1"],
                            }
                        ],
                        "divergences": [
                            {
                                "divergence_id": "DIV-1",
                                "axis": "boundary",
                                "option_ids": ["opt-1", "opt-2"],
                                "statement": "In-place handler vs standalone CatalogService",
                            }
                        ],
                    }
                )
            )
        if "OptionRevision JSON" in text:
            extra_assump = (
                ["opt-1 keeps SQLite storage", "bounded cursor <= 128"]
                if "Keep cursor bounded" in text
                else ["opt-1 keeps SQLite storage"]
            )
            summary_text = (
                "Bounded cursor" if "Keep cursor bounded" in text else "Added PageCursor"
            )
            return pb.LLMResponse(
                content=json.dumps(
                    {
                        "option_id": "opt-1",
                        "target_paths": ["src/app.py", "src/pagination.py"],
                        "key_seams": ["GET /api/items", "PageCursor"],
                        "assumptions": extra_assump,
                        "tradeoffs": ["minimal_diff with dedicated cursor module"],
                        "summary": summary_text,
                        "responses": [
                            {
                                "challenge_id": "CH-1",
                                "decision": "revised",
                                "diff_summary": "Added src/pagination.py and PageCursor seam",
                            }
                        ],
                    }
                )
            )
        if "spec_only" in text or "TriageResult" in text or "Intake" in text:
            return pb.LLMResponse(content=spec_seed.model_dump_json())
        raise AssertionError(f"Unexpected prompt: {text[:160]}")

    return _respond


@contextmanager
def _make_backend(
    tmp_path: Path, responder: pb.MockResponder
) -> Iterator[tuple[RunStore, RunSupervisor, TestClient]]:
    (tmp_path / "src").mkdir(parents=True, exist_ok=True)
    (tmp_path / "src" / "app.py").write_text("def list_items():\n    return []\n", encoding="utf-8")
    store = RunStore(tmp_path / "olympus.db")
    prov = pb.MockLLMProvider(responder=responder)
    supervisor = RunSupervisor(
        store=store,
        workspace_root=tmp_path,
        artifacts_root=tmp_path / "runs",
        provider_builder=lambda **_kw: prov,
    )
    service = AriadneApp(
        store=store,
        workspace_root=tmp_path,
        artifacts_root=tmp_path / "runs",
        supervisor=supervisor,
    )
    with TestClient(create_fastapi_app(service)) as client:
        yield store, supervisor, client


@contextmanager
def _make_client(
    tmp_path: Path, responder: pb.MockResponder
) -> Iterator[tuple[RunStore, TestClient]]:
    with _make_backend(tmp_path, responder) as (store, _supervisor, client):
        yield store, client


def test_legacy_run_projection_keeps_deliberation_null(tmp_path: Path) -> None:
    spec = _confirmed_spec()
    with _make_client(tmp_path, _scripted_responder(spec)) as (store, client):
        rid = store.create_run(title="legacy", workflow_name="product_blueprint")
        store.save_spec(rid, spec, actor="align")

        resp = client.get(f"/api/runs/{rid}")
        assert resp.status_code == 200
        assert resp.json()["projection"]["deliberation"] is None


def test_stage1_projection_dispose_and_align_repair(tmp_path: Path) -> None:
    seed = _confirmed_spec().model_copy(
        update={
            "minority_notes": [
                c.CritiqueNote(
                    id="N1",
                    perspective=c.CritiquePerspective.QA,
                    severity=c.CritiqueSeverity.BLOCKING,
                    summary="Missing pagination error case",
                    evidence_refs=["src/app.py:1"],
                )
            ]
        }
    )
    with _make_client(tmp_path, _scripted_responder(seed)) as (store, client):
        rid = store.create_run(title="s1", workflow_name="deliberative_blueprint")
        store.save_spec(rid, seed, actor="align")
        (tmp_path / "runs" / rid).mkdir(parents=True, exist_ok=True)
        summary = c.DeliberationSummary(
            stage="align_deliberation",
            choices=[
                c.DeliberationChoice(
                    choice_id="CH1", question="Public read?", options=["yes", "no"]
                )
            ],
            blocking_notes=seed.minority_notes,
            merged_notes=seed.minority_notes,
            suppressed_duplicates=1,
        )
        (tmp_path / "runs" / rid / "deliberation-align.json").write_text(
            summary.model_dump_json(), encoding="utf-8"
        )

        proj = client.get(f"/api/runs/{rid}").json()["projection"]
        assert proj["deliberation"]["stage1"]["suppressed_duplicates"] == 1
        assert proj["deliberation"]["stage1"]["unresolved_blocking_ids"] == ["N1"]

        disposed = client.post(
            f"/api/runs/{rid}/command",
            json={
                "action": "dispose_dissent",
                "note_id": "N1",
                "disposition": "adopt",
                "reason": "Cover 400 pagination errors",
            },
        )
        assert disposed.status_code == 200
        assert (
            disposed.json()["projection"]["deliberation"]["stage1"]["unresolved_blocking_ids"]
            == []
        )

        repaired = client.post(
            f"/api/runs/{rid}/command",
            json={
                "action": "ask_and_repair",
                "stage": "align_deliberation",
                "target_id": "N1",
                "message": "Clarify cursor error contract",
            },
        )
        assert repaired.status_code == 200, repaired.text
        assert (
            repaired.json()["projection"]["spec"]["goal"]
            == "Modular item catalog service (revised)"
        )
        assert any(
            ev["event_type"] == "deliberation.human_interjected"
            for ev in repaired.json()["projection"]["events"]
        )


def test_stage2_blocking_dissent_repair_add_option_and_sse_full_loop(tmp_path: Path) -> None:
    seed = _confirmed_spec()
    with _make_client(tmp_path, _scripted_responder(seed)) as (store, client):
        rid = store.create_run(title="s2-api", workflow_name="deliberative_blueprint")
        spec = seed.model_copy(update={"status": c.SpecStatus.CONFIRMED})
        store.save_spec(rid, spec, actor="align")

        # Approve GoalSpec so supervised workflow advances and pauses at gate_direction.
        store.record_approval(
            c.ApprovalRecord(
                run_id=rid,
                target=c.ApprovalTarget.GOAL_SPEC,
                target_id=spec.spec_id,
                target_hash=spec.content_hash,
                decision=c.ApprovalDecision.APPROVED,
                approver="human",
            )
        )
        store.set_run_status(rid, c.RunStatus.AWAITING_HUMAN, actor="test", stage="align")
        stage = DeliberationStage(
            store=store,
            provider=pb.MockLLMProvider(responder=_scripted_responder(seed)),
            workspace_root=tmp_path,
            artifacts_root=tmp_path / "runs",
        )
        delib_state = stage.run_deliberation(rid)
        store.append_event(
            run_id=rid,
            stage="graph",
            event_type="graph.paused",
            actor="graph",
            payload={"node": "gate_direction", "reason": "awaiting selection"},
        )

        before_events = len(store.list_events(rid))
        before_bytes = stage.state_path(rid).read_bytes()

        blocked = client.post(
            f"/api/runs/{rid}/command",
            json={"action": "select_direction", "selected_option_id": "opt-1", "sync": True},
        )
        assert blocked.status_code == 400
        assert blocked.json()["ok"] is False
        assert "CH-1" in blocked.json()["error"]
        assert len(store.list_events(rid)) == before_events
        assert stage.state_path(rid).read_bytes() == before_bytes

        # Repair opt-1 locally without altering peer routes opt-2 / opt-3.
        before_opt2 = next(o for o in delib_state.options if o.option_id == "opt-2")
        repair_resp = client.post(
            f"/api/runs/{rid}/command",
            json={
                "action": "ask_and_repair",
                "operation_id": "op-repair-1",
                "stage": "design_deliberation",
                "target_id": "opt-1",
                "message": "Keep cursor bounded",
            },
        )
        assert repair_resp.status_code == 200
        s2 = repair_resp.json()["projection"]["deliberation"]["stage2"]
        assert len(s2["interjections"]) == 1
        opt2_after = next(o for o in s2["options"] if o["option_id"] == "opt-2")
        assert opt2_after["revision_index"] == before_opt2.revision_index
        assert opt2_after["target_paths"] == before_opt2.target_paths
        assert repair_resp.json()["projection"]["hitl_banner"]["kind"] == "direction_gate"

        # Idempotent replay returns deduplicated result.
        replay = client.post(
            f"/api/runs/{rid}/command",
            json={
                "action": "ask_and_repair",
                "operation_id": "op-repair-1",
                "stage": "design_deliberation",
                "target_id": "opt-1",
                "message": "Keep cursor bounded",
            },
        )
        assert replay.status_code == 200
        assert replay.json()["command_result"]["deduplicated"] is True

        # Add custom option -> creates opt-4 + CH-4 and keeps gate_direction banner active.
        added = client.post(
            f"/api/runs/{rid}/command",
            json={
                "action": "add_option",
                "constraint_description": "Add read hook without schema change",
            },
        )
        assert added.status_code == 200
        assert added.json()["command_result"]["option_id"] == "opt-4"
        assert added.json()["projection"]["hitl_banner"]["kind"] == "direction_gate"

        # Stale expected_state_revision triggers 409 Conflict.
        conflict = client.post(
            f"/api/runs/{rid}/command",
            json={
                "action": "dispose_dissent",
                "expected_state_revision": 0,
                "dispositions": [
                    {"challenge_id": "CH-1", "disposition": "adopt", "reason": "Add PageCursor"}
                ],
            },
        )
        assert conflict.status_code == 409

        # Dispose CH-1, then select_direction + sync auto-advance -> pauses at gate_design.
        disposed = client.post(
            f"/api/runs/{rid}/command",
            json={
                "action": "dispose_dissent",
                "dispositions": [
                    {"challenge_id": "CH-1", "disposition": "adopt", "reason": "Add PageCursor"}
                ],
            },
        )
        assert disposed.status_code == 200

        selected = client.post(
            f"/api/runs/{rid}/command",
            json={
                "action": "select_direction",
                "selected_option_id": "opt-1",
                "absorbed_points": ["Keep cursor bounded"],
                "sync": True,
            },
        )
        assert selected.status_code == 200
        proj = selected.json()["projection"]
        assert proj["deliberation"]["stage2"]["decision"]["selected_option_id"] == "opt-1"
        assert proj["design"]["selected_option_id"] == "opt-1"
        assert proj["design"]["decision_ref"] == selected.json()["command_result"]["decision_id"]
        assert proj["workflow"]["paused"]["node"] == "gate_design"

        sse = client.get(f"/api/runs/{rid}/stream?once=1")
        assert sse.status_code == 200
        assert "deliberation.round_started" in sse.text
        assert "deliberation.direction_selected" in sse.text


@pytest.mark.parametrize("needs_clarification", [False, True])
def test_full_review_executes_before_spec_approval(
    tmp_path: Path, needs_clarification: bool
) -> None:
    from tests.unit.test_four_agent_deliberation import _four_agent_responder

    responder = _four_agent_responder(blocking_ambiguity=needs_clarification)
    with _make_client(tmp_path, responder) as (store, client):
        # A valid structured GoalSpec is exactly the input that used to bypass both nodes.
        raw = _confirmed_spec().model_dump_json()
        body = {"raw_input": raw, "workflow_name": "full_sdlc_tdd_review", "sync": True}
        started = client.post("/api/runs", json=body)
        assert started.status_code == 200, started.text
        rid = started.json()["run_id"]
        if needs_clarification:
            projection = client.get(f"/api/runs/{rid}").json()["projection"]
            assert projection["workflow"]["paused"]["node"] == "align"
            assert not any(
                ev.event_type == "deliberation.agent_started" for ev in store.list_events(rid)
            )
            clarified = client.post(
                f"/api/runs/{rid}/command",
                json={
                    "action": "clarify",
                    "answers": {"A1": "移动端优先图文笔记社区"},
                    "sync": True,
                },
            )
            assert clarified.status_code == 200, clarified.text

        proj = client.get(f"/api/runs/{rid}").json()["projection"]
        assert proj["workflow"]["paused"]["node"] == "gate_spec"
        assert proj["workflow"]["node_statuses"]["critic"] == "completed"
        assert proj["spec_approved"] is False
        assert proj["design"] is None and proj["plan"] is None
        assert proj["raw_input"] == raw
        events = store.list_events(rid)
        assert [ev.payload["node"] for ev in events if ev.event_type == "graph.node_started"] == [
            "align", "critic", "gate_spec"
        ]
        turns = [ev for ev in events if ev.event_type == "deliberation.agent_completed"]
        assert len(turns) == 8
        assert {ev.payload["role"] for ev in turns} == {
            "captain", "researcher", "logician", "contrarian"
        }
        review = proj["deliberation"]["stage1"]["four_agent"]
        assert review["active_phase"] == "ready"
        assert len(review["rounds"][0]["reports"]) == 3
        assert len(review["rounds"][0]["debate_messages"]) == 3

        # Normal delivery keeps its old intake route, with no extra model calls.
        regular = client.post("/api/runs", json={**body, "workflow_name": "full_sdlc_tdd"})
        assert regular.status_code == 200, regular.text
        normal_events = store.list_events(regular.json()["run_id"])
        assert [
            ev.payload["node"] for ev in normal_events if ev.event_type == "graph.node_started"
        ] == ["intake", "gate_spec"]


def test_supervisor_approve_spec_routes_into_stage2_deliberation(tmp_path: Path) -> None:
    seed = _confirmed_spec()
    with _make_client(tmp_path, _scripted_responder(seed)) as (_, client):
        started = client.post(
            "/api/runs",
            json={
                "title": "auto-s2",
                "raw_input": "Build a modular item catalog service",
                "workflow_name": "deliberative_blueprint",
                "sync": True,
            },
        )
        assert started.status_code == 200
        rid = started.json()["run_id"]
        paused_at_spec = client.get(f"/api/runs/{rid}").json()["projection"]
        assert paused_at_spec["workflow"]["paused"]["node"] == "gate_spec"

        approved = client.post(
            f"/api/runs/{rid}/command",
            json={"action": "approve_spec", "sync": True},
        )
        assert approved.status_code == 200
        proj = approved.json()["projection"]
        assert proj["workflow"]["paused"]["node"] == "gate_direction"
        assert proj["hitl_banner"]["kind"] == "direction_gate"
        assert len(proj["deliberation"]["stage2"]["options"]) == 3


def test_stage1_code_conflict_clears_and_failed_repair_leaves_zero_events(
    tmp_path: Path,
) -> None:
    cf = c.CodeConflictItem(
        conflict_id="CF1",
        summary="Public API conflicts with private admin middleware",
        evidence_refs=["src/app.py:1"],
        blocking=True,
    )
    seed = _confirmed_spec().model_copy(
        update={
            "minority_notes": [
                c.CritiqueNote(
                    id="CF1",
                    perspective=c.CritiquePerspective.ENGINEERING,
                    severity=c.CritiqueSeverity.BLOCKING,
                    summary=cf.summary,
                    evidence_refs=cf.evidence_refs,
                )
            ]
        }
    )
    with _make_client(tmp_path, _scripted_responder(seed)) as (store, client):
        rid = store.create_run(title="s1-cf", workflow_name="deliberative_blueprint")
        store.save_spec(rid, seed, actor="align")
        (tmp_path / "runs" / rid).mkdir(parents=True, exist_ok=True)
        summary = c.DeliberationSummary(
            stage="align_deliberation",
            code_conflicts=[cf],
            blocking_notes=seed.minority_notes,
            merged_notes=seed.minority_notes,
        )
        (tmp_path / "runs" / rid / "deliberation-align.json").write_text(
            summary.model_dump_json(), encoding="utf-8"
        )

        before_events = len(store.list_events(rid))
        blocked = client.post(
            f"/api/runs/{rid}/command",
            json={
                "action": "ask_and_repair",
                "stage": "align_deliberation",
                "target_id": "CF1",
                "message": "Try repair while blocking conflict remains",
            },
        )
        assert blocked.status_code == 400
        assert len(store.list_events(rid)) == before_events

        proj_before = client.get(f"/api/runs/{rid}").json()["projection"]
        assert proj_before["deliberation"]["stage1"]["unresolved_blocking_ids"] == ["CF1"]

        disposed = client.post(
            f"/api/runs/{rid}/command",
            json={
                "action": "dispose_dissent",
                "note_id": "CF1",
                "disposition": "adopt",
                "reason": "Cover 400 pagination errors",
            },
        )
        assert disposed.status_code == 200
        assert (
            disposed.json()["projection"]["deliberation"]["stage1"]["unresolved_blocking_ids"]
            == []
        )

        # Stage 1 human_interjected must stay in stage1 and never fabricate stage2 / direction_gate.
        repaired = client.post(
            f"/api/runs/{rid}/command",
            json={
                "action": "ask_and_repair",
                "stage": "align_deliberation",
                "target_id": "CF1",
                "message": "Clarify cursor error contract",
            },
        )
        assert repaired.status_code == 200
        latest_spec = store.get_run(rid)["spec"]
        assert latest_spec is not None
        store.record_approval(
            c.ApprovalRecord(
                run_id=rid,
                target=c.ApprovalTarget.GOAL_SPEC,
                target_id=latest_spec.spec_id,
                target_hash=latest_spec.content_hash,
                decision=c.ApprovalDecision.APPROVED,
                approver="human",
            )
        )
        after_s1 = client.get(f"/api/runs/{rid}").json()["projection"]
        assert len(after_s1["deliberation"]["stage1"]["interjections"]) == 1
        assert after_s1["deliberation"]["stage2"] is None
        assert after_s1["hitl_banner"] is None


def test_direction_gate_hidden_while_stage2_running_or_cancelled(tmp_path: Path) -> None:
    seed = _confirmed_spec().model_copy(update={"status": c.SpecStatus.CONFIRMED})
    with _make_client(tmp_path, _scripted_responder(seed)) as (store, client):
        rid = store.create_run(title="s2-guards", workflow_name="deliberative_blueprint")
        store.save_spec(rid, seed, actor="align")
        store.record_approval(
            c.ApprovalRecord(
                run_id=rid,
                target=c.ApprovalTarget.GOAL_SPEC,
                target_id=seed.spec_id,
                target_hash=seed.content_hash,
                decision=c.ApprovalDecision.APPROVED,
                approver="human",
            )
        )
        store.set_run_status(rid, c.RunStatus.RUNNING, actor="supervisor", stage="graph")

        # 1. Stage 2 round_started + option_submitted before deliberation-design.json exists.
        store.append_event(
            run_id=rid,
            stage="design_deliberation",
            event_type="deliberation.round_started",
            actor="deliberation",
            payload={"stage": "design_deliberation", "round_index": 0, "trigger": "initial"},
        )
        store.append_event(
            run_id=rid,
            stage="design_deliberation",
            event_type="deliberation.option_submitted",
            actor="deliberation",
            payload={
                "option_id": "opt-1",
                "option": _option_payload(
                    "opt-1", "minimal_diff", ["src/app.py"], ["GET /api/items"]
                ),
            },
        )
        in_flight = client.get(f"/api/runs/{rid}").json()["projection"]
        assert len(in_flight["deliberation"]["stage2"]["options"]) == 1
        assert in_flight["hitl_banner"] is None

        # 2. Complete Stage 2 normally -> direction_gate appears; open interjection hides it.
        stage = DeliberationStage(
            store=store,
            provider=pb.MockLLMProvider(responder=_scripted_responder(seed)),
            workspace_root=tmp_path,
            artifacts_root=tmp_path / "runs",
        )
        stage.run_deliberation(rid)
        store.set_run_status(rid, c.RunStatus.AWAITING_HUMAN, actor="supervisor", stage="graph")
        ready = client.get(f"/api/runs/{rid}").json()["projection"]
        assert ready["hitl_banner"]["kind"] == "direction_gate"

        store.append_event(
            run_id=rid,
            stage="design_deliberation",
            event_type="deliberation.round_started",
            actor="deliberation",
            payload={
                "stage": "design_deliberation",
                "round_index": 2,
                "trigger": "human_interjection",
                "target_id": "opt-1",
            },
        )
        repairing = client.get(f"/api/runs/{rid}").json()["projection"]
        assert repairing["hitl_banner"] is None

        store.append_event(
            run_id=rid,
            stage="design_deliberation",
            event_type="deliberation.round_completed",
            actor="deliberation",
            payload={
                "stage": "design_deliberation",
                "round_index": 2,
                "trigger": "human_interjection",
                "target_id": "opt-1",
            },
        )
        # 3. Cancelled run must never display direction_gate.
        store.set_run_status(rid, c.RunStatus.CANCELLED, actor="human", stage="graph")
        cancelled = client.get(f"/api/runs/{rid}").json()["projection"]
        assert cancelled["hitl_banner"] is None


def test_stage2_concurrent_commands_serialize_cas_and_block_active_run(tmp_path: Path) -> None:
    seed = _confirmed_spec().model_copy(update={"status": c.SpecStatus.CONFIRMED})
    entered_revision = threading.Event()
    release_revision = threading.Event()
    base_responder = _scripted_responder(seed)

    def _gated_responder(
        msgs: Sequence[pb.ChatMessage], *args: Any, **kwargs: Any
    ) -> pb.LLMResponse:
        text = "\n".join(m.content for m in msgs)
        if "OptionRevision JSON" in text:
            entered_revision.set()
            assert release_revision.wait(timeout=5.0)
        return base_responder(msgs, *args, **kwargs)

    with _make_backend(tmp_path, _gated_responder) as (store, supervisor, client):
        rid = store.create_run(title="s2-conc", workflow_name="deliberative_blueprint")
        store.save_spec(rid, seed, actor="align")
        store.record_approval(
            c.ApprovalRecord(
                run_id=rid,
                target=c.ApprovalTarget.GOAL_SPEC,
                target_id=seed.spec_id,
                target_hash=seed.content_hash,
                decision=c.ApprovalDecision.APPROVED,
                approver="human",
            )
        )
        store.set_run_status(rid, c.RunStatus.AWAITING_HUMAN, actor="test", stage="align")
        stage = DeliberationStage(
            store=store,
            provider=pb.MockLLMProvider(responder=base_responder),
            workspace_root=tmp_path,
            artifacts_root=tmp_path / "runs",
        )
        stage.run_deliberation(rid)

        # Two concurrent requests with distinct operation_ids serialize cleanly via run lock.
        results: dict[str, Any] = {}

        def _run_repair() -> None:
            results["repair"] = client.post(
                f"/api/runs/{rid}/command",
                json={
                    "action": "ask_and_repair",
                    "operation_id": "op-conc-repair",
                    "stage": "design_deliberation",
                    "target_id": "opt-1",
                    "message": "Keep cursor bounded",
                },
            )

        def _run_add() -> None:
            assert entered_revision.wait(timeout=5.0)
            results["add"] = client.post(
                f"/api/runs/{rid}/command",
                json={
                    "action": "add_option",
                    "operation_id": "op-conc-add",
                    "constraint_description": "Add read hook without schema change",
                },
            )

        t1 = threading.Thread(target=_run_repair)
        t2 = threading.Thread(target=_run_add)
        t1.start()
        t2.start()
        assert entered_revision.wait(timeout=5.0)
        release_revision.set()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)

        assert results["repair"].status_code == 200
        assert results["add"].status_code == 200
        final_s2 = client.get(f"/api/runs/{rid}").json()["projection"]["deliberation"]["stage2"]
        opt1 = next(o for o in final_s2["options"] if o["option_id"] == "opt-1")
        assert len(opt1["revisions"]) == 2
        assert any(o["option_id"] == "opt-4" for o in final_s2["options"])

        # Stage 2 command bumped state_revision: re-using pre-command revision triggers 409.
        rev_before_dispose = store.get_run(rid)["state_revision"]
        ok_dispose = client.post(
            f"/api/runs/{rid}/command",
            json={
                "action": "dispose_dissent",
                "operation_id": "op-cas-1",
                "expected_state_revision": rev_before_dispose,
                "dispositions": [
                    {"challenge_id": "CH-1", "disposition": "adopt", "reason": "Add PageCursor"}
                ],
            },
        )
        assert ok_dispose.status_code == 200
        assert store.get_run(rid)["state_revision"] == rev_before_dispose + 1

        stale_op = client.post(
            f"/api/runs/{rid}/command",
            json={
                "action": "select_direction",
                "operation_id": "op-cas-2",
                "expected_state_revision": rev_before_dispose,
                "selected_option_id": "opt-1",
            },
        )
        assert stale_op.status_code == 409

        # Active workflow turn rejects new deliberation commands (409) but replays cached op (200).
        with supervisor._guard:
            supervisor._active_tokens[rid] = 99
        try:
            active_reject = client.post(
                f"/api/runs/{rid}/command",
                json={
                    "action": "select_direction",
                    "operation_id": "op-while-active",
                    "selected_option_id": "opt-1",
                },
            )
            assert active_reject.status_code == 409

            replay = client.post(
                f"/api/runs/{rid}/command",
                json={
                    "action": "dispose_dissent",
                    "operation_id": "op-cas-1",
                    "expected_state_revision": rev_before_dispose,
                    "dispositions": [
                        {
                            "challenge_id": "CH-1",
                            "disposition": "adopt",
                            "reason": "Add PageCursor",
                        }
                    ],
                },
            )
            assert replay.status_code == 200
            assert replay.json()["command_result"]["deduplicated"] is True
        finally:
            with supervisor._guard:
                supervisor._active_tokens.pop(rid, None)

        # Pause racing mid-LLM call in add_option triggers CAS failure via expected_revision.
        race_gate = threading.Event()
        release_race = threading.Event()
        race_store = store

        def _pause_mid_llm(msgs: Sequence[pb.ChatMessage], *a: Any, **kw: Any) -> pb.LLMResponse:
            text = "\n".join(m.content for m in msgs)
            if "constraint_axis='custom'" in text:
                if not race_gate.is_set():
                    race_gate.set()
                    race_store.set_run_status(
                        rid, c.RunStatus.PAUSED, actor="human", stage="graph"
                    )
                    release_race.set()
                return pb.LLMResponse(
                    content=json.dumps(
                        _option_payload(
                            "opt-5",
                            "custom",
                            ["src/hooks2.py"],
                            ["hook:after_list"],
                            custom="Second custom option",
                        )
                    )
                )
            if "DeliberationReview JSON" in text and "target_option_id='opt-5'" in text:
                return pb.LLMResponse(content=json.dumps({"challenges": [], "divergences": []}))
            return base_responder(msgs, *a, **kw)

        supervisor._providers[rid] = pb.MockLLMProvider(responder=_pause_mid_llm)
        pre_pause_rev = store.get_run(rid)["state_revision"]
        raced = client.post(
            f"/api/runs/{rid}/command",
            json={
                "action": "add_option",
                "operation_id": "op-raced-add",
                "expected_state_revision": pre_pause_rev,
                "constraint_description": "Second custom option",
            },
        )
        assert release_race.is_set()
        assert raced.status_code == 409
        assert not any(
            o.option_id == "opt-5" for o in stage.load_state(rid).options  # type: ignore[union-attr]
        )


@pytest.mark.parametrize("reverse_order", [False, True])
def test_stage1_web_projection_preserves_colliding_note_ids_and_independent_dispose(
    tmp_path: Path, reverse_order: bool
) -> None:
    product = c.CritiqueNote(
        id="N1",
        perspective=c.CritiquePerspective.PRODUCT,
        severity=c.CritiqueSeverity.WARNING,
        summary="首页需要补充新用户引导",
    )
    qa = c.CritiqueNote(
        id="N1",
        perspective=c.CritiquePerspective.QA,
        severity=c.CritiqueSeverity.BLOCKING,
        summary="未发布的草稿不应出现在公开搜索结果中",
    )
    ordered = [qa, product] if reverse_order else [product, qa]
    raw_summary = c.DeliberationSummary(
        stage="align_deliberation",
        merged_notes=ordered,
        blocking_notes=[qa],
    )
    fused_spec = _fuse_deliberation_into_spec(_confirmed_spec(), raw_summary)

    with _make_client(tmp_path, _scripted_responder(fused_spec)) as (store, client):
        rid = store.create_run(title="s1-collision", workflow_name="deliberative_blueprint")
        store.save_spec(rid, fused_spec, actor="align")
        (tmp_path / "runs" / rid).mkdir(parents=True, exist_ok=True)
        # Deliberately write raw colliding note IDs to disk to also verify projection resilience.
        (tmp_path / "runs" / rid / "deliberation-align.json").write_text(
            raw_summary.model_dump_json(), encoding="utf-8"
        )

        proj = client.get(f"/api/runs/{rid}").json()["projection"]
        stage1 = proj["deliberation"]["stage1"]
        notes_by_id = {n["id"]: n for n in stage1["merged_notes"]}
        assert len(stage1["merged_notes"]) == 2
        assert set(notes_by_id) == {"product-N1", "qa-N1"}
        assert notes_by_id["product-N1"]["severity"] == "warning"
        assert notes_by_id["qa-N1"]["severity"] == "blocking"
        assert stage1["unresolved_blocking_ids"] == ["qa-N1"]

        # Normal spec confirmation must fail while QA blocker is unresolved.
        with pytest.raises(ValueError, match="unresolved blockers"):
            RunControl(store).confirm_spec(run_id=rid, approver="offline-test")

        # Disposing only the product warning leaves QA blocker unresolved.
        disp_prod = client.post(
            f"/api/runs/{rid}/command",
            json={
                "action": "dispose_dissent",
                "note_id": "product-N1",
                "disposition": "defer_out_of_scope",
                "reason": "新用户引导排期到下一期",
            },
        )
        assert disp_prod.status_code == 200, disp_prod.text
        stage1_after_prod = disp_prod.json()["projection"]["deliberation"]["stage1"]
        after_prod_by_id = {n["id"]: n for n in stage1_after_prod["merged_notes"]}
        assert len(stage1_after_prod["merged_notes"]) == 2
        assert after_prod_by_id["product-N1"]["resolved"] is True
        assert after_prod_by_id["qa-N1"]["resolved"] is False
        assert stage1_after_prod["unresolved_blocking_ids"] == ["qa-N1"]
        with pytest.raises(ValueError, match="unresolved blockers"):
            RunControl(store).confirm_spec(run_id=rid, approver="offline-test")

        # Refreshing projection repeatedly never duplicates notes or drops QA blocker.
        refreshed = client.get(f"/api/runs/{rid}").json()["projection"]["deliberation"]["stage1"]
        assert len(refreshed["merged_notes"]) == 2
        assert refreshed["unresolved_blocking_ids"] == ["qa-N1"]

        # Disposing the QA blocker clears blockers and allows normal confirmation.
        disp_qa = client.post(
            f"/api/runs/{rid}/command",
            json={
                "action": "dispose_dissent",
                "note_id": "qa-N1",
                "disposition": "adopt",
                "reason": "公开搜索仅返回 published 状态内容",
            },
        )
        assert disp_qa.status_code == 200, disp_qa.text
        stage1_after_qa = disp_qa.json()["projection"]["deliberation"]["stage1"]
        assert len(stage1_after_qa["merged_notes"]) == 2
        assert stage1_after_qa["unresolved_blocking_ids"] == []
        confirmed = RunControl(store).confirm_spec(run_id=rid, approver="offline-test")
        assert confirmed.status == c.SpecStatus.CONFIRMED


def test_stage1_four_agent_projection_round_failed_and_corrupted_json(tmp_path: Path) -> None:
    from olympus.web.projection import build_run_projection

    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(title="four-agent-proj", workflow_name="deliberative_blueprint")
    store.save_spec(rid, _confirmed_spec(), actor="align")
    store.set_run_status(rid, c.RunStatus.AWAITING_HUMAN, actor="align", stage="align")

    # 1. Corrupted deliberation-align.json degrades gracefully without crashing projection
    bad_file = tmp_path / "runs" / rid / "deliberation-align.json"
    bad_file.parent.mkdir(parents=True, exist_ok=True)
    bad_file.write_text("{broken json", encoding="utf-8")
    corrupted_proj = build_run_projection(
        store, run_id=rid, workspace_root=tmp_path, artifacts_root=tmp_path / "runs"
    )
    assert corrupted_proj["deliberation"] is not None
    assert corrupted_proj["deliberation"]["stage1"]["choices"] == []
    assert corrupted_proj["deliberation"]["stage1"]["four_agent"] is None
    bad_file.unlink()

    # 2. Mid-round running event hides spec_gate and sets active_phase != ready
    store.set_run_status(rid, c.RunStatus.ALIGNING, actor="align:captain", stage="align")
    store.append_event(
        run_id=rid,
        stage="align",
        event_type="deliberation.round_started",
        actor="align:captain",
        payload={"stage": "align_deliberation", "round_index": 0, "mode": "four_agent"},
    )
    store.append_event(
        run_id=rid,
        stage="align",
        event_type="deliberation.agent_completed",
        actor="align:captain:decompose",
        payload={
            "stage": "align_deliberation",
            "round_index": 0,
            "turn_id": "fa_cap_1",
            "phase": "decompose",
            "role": "captain",
            "status": "completed",
            "plan": {
                "problem_framing": "实时拆解核心张力",
                "key_tensions": ["加好友是否需同意"],
                "mandates": [],
            },
        },
    )
    store.append_event(
        run_id=rid,
        stage="align",
        event_type="deliberation.agent_completed",
        actor="align:researcher:investigate",
        payload={
            "stage": "align_deliberation",
            "round_index": 0,
            "turn_id": "fa_res_1",
            "phase": "investigate",
            "role": "researcher",
            "status": "completed",
            "report": {
                "role": "researcher",
                "headline": "主流程四页闭环",
                "findings": [
                    {"finding_id": "F1", "title": "四类页面", "detail": "登录、联系人、会话、聊天"}
                ],
                "proposed_requirements": [],
                "blind_spots_flagged": [],
            },
        },
    )
    store.append_event(
        run_id=rid,
        stage="align",
        event_type="deliberation.agent_completed",
        actor="align:researcher:debate",
        payload={
            "stage": "align_deliberation",
            "round_index": 0,
            "turn_id": "fa_res_2",
            "phase": "debate",
            "role": "researcher",
            "status": "completed",
            "debate_messages": [
                {
                    "message_id": "D1",
                    "from_role": "researcher",
                    "to_role": "logician",
                    "stance": "challenge",
                    "claim": "拉群人数口径说岔了",
                    "reasoning": "一边写至少两人一边写一人",
                    "suggested_resolution": "统一为至少两人",
                }
            ],
        },
    )
    store.append_event(
        run_id=rid,
        stage="align",
        event_type="deliberation.agent_started",
        actor="align:logician:investigate",
        payload={
            "stage": "align_deliberation",
            "round_index": 0,
            "turn_id": "fa_log_1",
            "phase": "investigate",
            "role": "logician",
        },
    )
    in_flight = build_run_projection(
        store, run_id=rid, workspace_root=tmp_path, artifacts_root=tmp_path / "runs"
    )
    fa_live = in_flight["deliberation"]["stage1"]["four_agent"]
    assert fa_live["active_phase"] == "investigate"
    assert len(fa_live["rounds"]) == 1
    assert fa_live["rounds"][0]["plan"]["problem_framing"] == "实时拆解核心张力"
    assert fa_live["rounds"][0]["reports"][0]["headline"] == "主流程四页闭环"
    assert fa_live["rounds"][0]["debate_messages"][0]["claim"] == "拉群人数口径说岔了"
    assert in_flight["hitl_banner"] is None

    # 3. round_failed terminal event unlocks active_phase -> "ready" and restores spec_gate
    store.append_event(
        run_id=rid,
        stage="align",
        event_type="deliberation.round_failed",
        actor="align:captain",
        payload={
            "stage": "align_deliberation",
            "round_index": 0,
            "mode": "four_agent",
            "error": "upstream outage",
        },
    )
    store.set_run_status(rid, c.RunStatus.AWAITING_HUMAN, actor="align:captain", stage="align")
    recovered = build_run_projection(
        store, run_id=rid, workspace_root=tmp_path, artifacts_root=tmp_path / "runs"
    )
    fa = recovered["deliberation"]["stage1"]["four_agent"]
    assert fa["active_phase"] == "ready"
    assert any(t["turn_id"] == "fa_log_1" and t["status"] == "failed" for t in fa["agent_runs"])
    assert fa["rounds"] == []
    assert recovered["hitl_banner"]["kind"] == "spec_gate"


def test_stage1_four_agent_http_api_ruling_override_and_reentry_mutex(tmp_path: Path) -> None:
    from tests.unit.test_four_agent_deliberation import _four_agent_responder, _seed_spec

    from olympus.core.store import ConcurrencyConflictError
    from olympus.stages.align import AlignStage

    base = _four_agent_responder(with_pending_decision=True)
    entered = threading.Event()
    release = threading.Event()
    block_ruling = {"enabled": False}

    def gated_responder(
        msgs: Sequence[pb.ChatMessage], tools: Sequence[pb.ToolSpec]
    ) -> pb.LLMResponse:
        if (
            block_ruling["enabled"]
            and msgs
            and "applying authoritative HUMAN rulings" in msgs[0].content
        ):
            entered.set()
            assert release.wait(timeout=10.0)
        return base(msgs, tools)

    with _make_backend(tmp_path, gated_responder) as (store, supervisor, client):
        rid = store.create_run(title="做一个小红书", workflow_name="deliberative_blueprint")
        _seed_spec(store, rid, "做一个小红书")
        stage = AlignStage(
            store=store,
            provider=pb.MockLLMProvider(responder=base),
            workspace_root=tmp_path,
            trace_dir=tmp_path / "runs",
        )
        r0_spec = stage.run_four_agent_deliberation(
            run_id=rid, raw_goal="做一个小红书", workspace_mode="greenfield"
        )

        # Invalid ruling ID -> HTTP 400 and status/revision stay untouched
        before = store.get_run(rid)
        bad = client.post(
            f"/api/runs/{rid}/command",
            json={
                "action": "ask_and_repair",
                "stage": "align_deliberation",
                "target_id": "human_rulings",
                "message": json.dumps({"rulings": {"HD-999": {"answer": "无效"}}}),
            },
        )
        assert bad.status_code == 400
        assert store.get_run(rid)["status"] == c.RunStatus.AWAITING_HUMAN
        assert store.get_run(rid)["state_revision"] == before["state_revision"]

        # Concurrent execute_ask_and_repair on the same run_id is rejected via per-run mutex
        block_ruling["enabled"] = True
        results: list[object] = []

        def first_ruling() -> None:
            try:
                results.append(
                    supervisor.execute_ask_and_repair(
                        rid,
                        stage="align_deliberation",
                        target_id="human_rulings",
                        message=json.dumps(
                            {
                                "round_index": 0,
                                "spec_hash": r0_spec.content_hash,
                                "rulings": {
                                    "HD-1": {
                                        "option_id": "opt-b",
                                        "answer": "按页分页加载（每页20条）",
                                    }
                                },
                            },
                            ensure_ascii=False,
                        ),
                        actor="human",
                        expected_revision=None,
                    )
                )
            except Exception as exc:  # pragma: no cover - asserted below
                results.append(exc)

        t1 = threading.Thread(target=first_ruling)
        t1.start()
        try:
            assert entered.wait(timeout=10.0)
            with pytest.raises(ConcurrencyConflictError):
                supervisor.execute_ask_and_repair(
                    rid,
                    stage="align_deliberation",
                    target_id=None,
                    message="并发重入追问",
                    actor="human",
                    expected_revision=None,
                )
        finally:
            release.set()
            block_ruling["enabled"] = False
            t1.join(timeout=10.0)
        assert len(results) == 1 and isinstance(results[0], dict)

        # Projection reflects completed human ruling + new revision round + cleared blocker
        proj = client.get(f"/api/runs/{rid}").json()["projection"]
        fa = proj["deliberation"]["stage1"]["four_agent"]
        assert fa["active_phase"] == "ready"
        assert fa["rounds"][0]["pending_decisions"][0]["chosen_option_id"] == "opt-b"
        assert fa["rounds"][-1]["round_index"] == 1
        assert fa["rounds"][-1]["pending_decisions"] == []
        assert any(
            "按页分页加载（每页20条）" in cf["resolution"]
            for cf in fa["rounds"][-1]["resolved_conflicts"]
        )
        assert proj["spec"]["open_ambiguities"] == []


def test_four_agent_resume_node_routes_to_critic_despite_pre_critic_minority_note(
    tmp_path: Path,
) -> None:
    """Answered ambiguities must enter 4-agent critic even with a stale blocking note."""
    from olympus.graph.loader import load_workflow

    base_wf = load_workflow("deliberative_blueprint")
    four_agent_nodes = [
        node.model_copy(
            update={"params": {**node.params, "four_agent": True}}
        )
        if node.type == "critic_parallel"
        else node
        for node in base_wf.nodes
    ]
    wf = base_wf.model_copy(update={"nodes": four_agent_nodes})

    store = RunStore(tmp_path / "olympus.db")
    supervisor = RunSupervisor(
        store=store,
        workspace_root=tmp_path,
        artifacts_root=tmp_path / "runs",
    )
    rid = store.create_run(title="赛车小游戏", workflow_name="deliberative_blueprint")
    spec = c.GoalSpec(
        spec_id="SPEC-RACE-1",
        version=2,
        goal="做一款页面赛车小游戏。",
        deliverable_kind=c.DeliverableKind.WEB_APP,
        requirements=[
            c.RequirementItem(
                id="REQ-1",
                description="玩家可控制赛车在赛道上躲避障碍并计分。",
                acceptance_criteria=["WHEN 玩家按下方向键 THE SYSTEM SHALL 移动赛车并更新分数"],
            )
        ],
        open_ambiguities=[
            c.AmbiguityItem(
                id="AMB-1",
                question="视角形式？",
                impact="决定画面渲染方式",
                options=["2D 俯视", "伪 3D 追逐"],
                default_assumption="2D 俯视",
                blocking=True,
                answer="伪 3D 追逐",
            )
        ],
        minority_notes=[
            c.CritiqueNote(
                id="NOTE-1",
                perspective="product",
                severity=c.CritiqueSeverity.BLOCKING,
                summary="残留的前置阻断笔记不应导致跳过四角色多体讨论",
                evidence_refs=["Raw user goal"],
                resolved=False,
            )
        ],
        status=c.SpecStatus.AWAITING_HUMAN,
    )
    store.save_spec(rid, spec, actor="zeus")
    store.set_run_status(rid, c.RunStatus.AWAITING_HUMAN, actor="supervisor", stage="graph")

    snap = store.get_run(rid)
    assert supervisor.resume_node(wf, snap) == "critic"

    # Unanswered blocking ambiguity must stay at gate_spec (do not prematurely run critic).
    unanswered = spec.model_copy(
        update={
            "open_ambiguities": [spec.open_ambiguities[0].model_copy(update={"answer": None})]
        }
    )
    store.save_spec(rid, unanswered, actor="align")
    assert supervisor.resume_node(wf, store.get_run(rid)) == "gate_spec"


def test_corrupted_stage1_summary_surfaces_error_and_fails_closed_in_resume_node(
    tmp_path: Path,
) -> None:
    """Corrupted deliberation-align.json must surface in projection and fail closed on resume."""
    from olympus.graph.loader import load_workflow
    from olympus.web.projection import build_run_projection

    base_wf = load_workflow("deliberative_blueprint")
    four_agent_nodes = [
        node.model_copy(update={"params": {**node.params, "four_agent": True}})
        if node.type == "critic_parallel"
        else node
        for node in base_wf.nodes
    ]
    wf = base_wf.model_copy(update={"nodes": four_agent_nodes})

    store = RunStore(tmp_path / "olympus.db")
    artifacts_root = tmp_path / "runs"
    supervisor = RunSupervisor(
        store=store,
        workspace_root=tmp_path,
        artifacts_root=artifacts_root,
    )
    rid = store.create_run(title="损坏摘要校验", workflow_name="deliberative_blueprint")
    spec = c.GoalSpec(
        spec_id="SPEC-CORRUPT-1",
        version=1,
        goal="测试摘要损坏的 fail-closed 行为。",
        deliverable_kind=c.DeliverableKind.WEB_APP,
        requirements=[
            c.RequirementItem(
                id="REQ-1",
                description="摘要损坏时不得静默跳过四角色评审。",
                acceptance_criteria=["WHEN 摘要损坏 THE SYSTEM SHALL 显式报错并暴露告警"],
            )
        ],
        open_ambiguities=[],
        status=c.SpecStatus.AWAITING_HUMAN,
    )
    store.save_spec(rid, spec, actor="align")
    store.set_run_status(rid, c.RunStatus.AWAITING_HUMAN, actor="supervisor", stage="graph")

    align_file = artifacts_root / rid / "deliberation-align.json"
    align_file.parent.mkdir(parents=True, exist_ok=True)
    align_file.write_text("{corrupted-json", encoding="utf-8")

    # 1. Read-only projection stays 200-resilient but surfaces explicit corruption_error.
    proj = build_run_projection(store, tmp_path, rid, artifacts_root=artifacts_root)
    s1 = proj["deliberation"]["stage1"]
    assert s1["corruption_error"] is not None
    assert "deliberation-align.json" in s1["corruption_error"]

    # 2. Supervisor resume_node fails closed instead of silently skipping critic to gate_spec.
    with pytest.raises(ValueError, match="Corrupted deliberation-align.json"):
        supervisor.resume_node(wf, store.get_run(rid))

    # 3. Valid legacy summary without four_agent still routes into 4-agent critic.
    align_file.write_text(
        c.DeliberationSummary(stage="align_deliberation").model_dump_json(),
        encoding="utf-8",
    )
    assert supervisor.resume_node(wf, store.get_run(rid)) == "critic"

"""API, projection, SSE, and OpenAPI integration tests for PR 3 deliberation commands."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

import olympus.core.contracts as c
import olympus.providers.base as pb
from olympus.core.store import RunStore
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
def _make_client(
    tmp_path: Path, responder: pb.MockResponder
) -> Iterator[tuple[RunStore, TestClient]]:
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

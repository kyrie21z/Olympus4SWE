"""Tests for Stage 1 multi-perspective deliberation, drivers, and read-only boundary."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

import olympus.core.contracts as c
import olympus.graph.loader as gl
import olympus.harness.driver as hd
import olympus.providers.base as pb
from olympus.core.store import ConcurrencyConflictError, RunStore
from olympus.graph.engine import run_graph
from olympus.stages.align import AlignStage


def _seed() -> c.GoalSpec:
    crit = c.AcceptanceCriterion(
        id="AC-1",
        pattern=c.EarsPattern.EVENT_DRIVEN,
        condition="打开首页",
        outcome="返回20条",
    )
    req = c.RequirementItem(id="R1", actor="读者", description="浏览信息流", ears_criteria=[crit])
    return c.GoalSpec(
        goal="构建图文笔记社区",
        deliverable_kind=c.DeliverableKind.WEB_APP,
        observable_surfaces=["Web"],
        actors=["读者"],
        test_seams=["GET /api/feed"],
        requirements=[req],
        out_of_scope=["私信"],
        status=c.SpecStatus.AWAITING_HUMAN,
    )


def _role(msgs: Sequence[pb.ChatMessage]) -> str:
    joined = "\n".join(m.content for m in msgs)
    return next(p for p in ("product", "engineering", "qa") if f"perspective='{p}'" in joined)


def _setup(tmp: Path, *, responder: Any = None, **kw: Any) -> tuple[RunStore, str, AlignStage]:
    store = RunStore(tmp / "olympus.db")
    rid = store.create_run(title="t", workflow_name="deliberative_blueprint")
    store.save_spec(rid, _seed(), actor="align")
    prov = pb.MockLLMProvider(responder=responder)
    stage = AlignStage(
        store=store,
        provider=prov,
        workspace_root=tmp,
        trace_dir=tmp / "runs",
        **kw,
    )
    return store, rid, stage


def _j(**kw: object) -> str:
    return json.dumps({"notes": [], **kw})


_PAYLOADS = {
    "product": _j(
        notes=[
            {
                "id": "N1",
                "perspective": "product",
                "severity": "warning",
                "summary": "Publisher onboarding flow is missing from core scope",
            }
        ],
        choices=[{"choice_id": "CH1", "question": "是否开放注册？", "options": ["自助", "预置"]}],
    ),
    "qa": _j(
        notes=[
            {
                "id": "N2",
                "perspective": "qa",
                "severity": "blocking",
                "summary": "Missing publisher onboarding flow in core scope!",
                "evidence_refs": ["docs/spec.md:7"],
            }
        ]
    ),
    "engineering": _j(
        code_conflicts=[
            {
                "conflict_id": "CF1",
                "summary": "Router freezes /api/feed",
                "evidence_refs": ["app/r.py:31"],
                "blocking": True,
            }
        ]
    ),
}


def test_stage1_deliberation_id_alignment_timing_and_resynthesis(tmp_path: Path) -> None:
    observed_during_critique: list[list[str]] = []

    def responder(msgs: Sequence[pb.ChatMessage], _t: Sequence[pb.ToolSpec]) -> pb.LLMResponse:
        if "Requirements Alignment Architect" in msgs[0].content:
            fused = _seed().model_copy(
                update={"goal": "图文社区（预置）", "test_seams": ["GET /api/v2/feed"]}
            )
            return pb.LLMResponse(content=fused.model_dump_json())
        assert "CritiqueOutput" in msgs[0].content
        observed_during_critique.append([e.event_type for e in store.list_events(rid)])
        return pb.LLMResponse(content=_PAYLOADS[_role(msgs)])

    store, rid, stage = _setup(tmp_path, responder=responder)
    updated = stage.critique_spec(run_id=rid, aggregate=True)

    # round_started must already be emitted BEFORE parallel critics run
    assert observed_during_critique
    assert all("deliberation.round_started" in evs for evs in observed_during_critique)

    # Merged N1 (elevated to BLOCKING) aligns GoalSpec blockers with DeliberationSummary IDs
    assert [n.id for n in updated.minority_notes] == ["N1", "CF1"]
    assert updated.minority_notes[0].severity == c.CritiqueSeverity.BLOCKING
    assert updated.minority_notes[0].evidence_refs == ["docs/spec.md:7"]
    assert [a.id for a in updated.open_ambiguities] == ["CH1"]
    assert set(updated.unresolved_blockers()) == {"ambiguity:CH1", "critique:N1", "critique:CF1"}

    art = tmp_path / "runs" / rid / "deliberation-align.json"
    summary_raw = json.loads(art.read_text("utf-8"))
    summary = c.DeliberationSummary.model_validate(summary_raw)
    assert summary.stage == "align_deliberation" and summary.suppressed_duplicates == 1
    assert set(summary.unresolved_blocking_ids) == {"N1", "CF1"}

    evs = [e.event_type for e in store.list_events(rid) if e.event_type.startswith("delib")]
    assert evs == ["deliberation.round_started", "deliberation.round_completed"]

    clarified = stage.apply_clarifications(
        run_id=rid,
        answers={"CH1": "预置"},
        resolutions={"N1": "预置", "CF1": "/api/v2/feed"},
    )
    resynthesized = stage.resynthesize_after_clarification(
        run_id=rid,
        raw_goal="构建图文笔记社区",
        strict_canonical=True,
    )
    assert not clarified.unresolved_blockers()
    assert resynthesized.test_seams == ["GET /api/v2/feed"]


def test_propose_spec_concurrency_conflict_skips_dirty_deliberation_writes(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(title="conflict", workflow_name="deliberative_blueprint")

    def responder(msgs: Sequence[pb.ChatMessage], _t: Sequence[pb.ToolSpec]) -> pb.LLMResponse:
        if "Requirements Alignment Architect" in msgs[0].content:
            return pb.LLMResponse(content=_seed().model_dump_json())
        # Cancel run mid-critique so post-critique concurrency check fires
        if _role(msgs) == "qa":
            store.set_run_status(rid, c.RunStatus.CANCELLED, actor="human", stage="align")
        return pb.LLMResponse(content=_PAYLOADS[_role(msgs)])

    stage = AlignStage(
        store=store,
        provider=pb.MockLLMProvider(responder=responder),
        workspace_root=tmp_path,
        trace_dir=tmp_path / "runs",
    )
    with pytest.raises(ConcurrencyConflictError):
        stage.propose_spec(
            run_id=rid,
            raw_goal="构建图文笔记社区",
            enable_critique=True,
            deliberate=True,
        )

    assert not (tmp_path / "runs" / rid / "deliberation-align.json").exists()
    events = [e.event_type for e in store.list_events(rid)]
    assert "deliberation.round_started" in events
    assert "deliberation.round_completed" not in events


def test_critique_without_deliberation_stays_compatible_and_yaml_opts_in(tmp_path: Path) -> None:
    store, run1, stage = _setup(
        tmp_path,
        responder=lambda m, _t: pb.LLMResponse(content=_PAYLOADS[_role(m)]),
    )
    legacy = stage.critique_spec(run_id=run1)
    assert [n.id for n in legacy.minority_notes] == ["N1", "N2"]
    assert not legacy.open_ambiguities
    assert not [e for e in store.list_events(run1) if e.event_type.startswith("deliberation.")]

    wf = gl.WorkflowDefinition.model_validate(
        {
            "name": "opt_in",
            "nodes": [
                {"name": "critic", "type": "critic_parallel", "params": {"deliberation": True}}
            ],
            "edges": [
                {"source": "START", "target": "critic"},
                {"source": "critic", "target": "END"},
            ],
        }
    )
    run2 = store.create_run(title="optin", workflow_name="opt_in")
    store.save_spec(run2, _seed(), actor="align")
    rt = gl.WorkflowRuntime(
        store=store,
        workspace_root=tmp_path,
        artifacts_root=tmp_path / "r",
        provider=stage.provider,
    )
    assert run_graph(gl.build_graph(wf), {"run_id": run2, "_runtime": rt})["route"] == "blocked"
    assert any(e.event_type == "deliberation.round_completed" for e in store.list_events(run2))


def test_heterogeneous_role_drivers_and_read_only_hard_boundary(tmp_path: Path) -> None:
    seen: dict[str, str | None] = {}

    class _Recorder:
        name, records_usage_internally = "recorder", True

        def run_turn(self, req: hd.DriverTurnRequest, **kw: object) -> hd.TurnOutcome:
            del kw
            seen[req.actor] = req.model
            return hd.TurnOutcome(
                completed=True,
                stop_reason="done",
                final_content='{"notes":[]}',
                steps_taken=1,
            )

    drivers = hd.ExecutionDriversConfig(
        stage_driver="recorder@default",
        role_drivers={"critic:product": "recorder@gpt-5-mini", "critic:qa": "recorder@sonnet"},
    )
    _, run1, stage1 = _setup(
        tmp_path,
        execution_drivers=drivers,
        driver_registry=hd.DriverRegistry({"recorder": _Recorder()}),
    )
    stage1.critique_spec(run_id=run1, aggregate=True)
    assert seen == {
        "align:critic-product": "gpt-5-mini",
        "align:critic-engineering": "default",
        "align:critic-qa": "sonnet",
    }

    target = tmp_path / "src" / "existing.py"
    target.parent.mkdir(parents=True)
    target.write_text("VALUE = 1\n", encoding="utf-8")
    exposed, blocked = [], []
    calls: dict[str, tuple[str, dict[str, Any]]] = {
        "product": ("write_file", {"path": "p.py", "content": "x"}),
        "qa": ("edit_file", {"path": "src/existing.py", "old_string": "1"}),
        "engineering": ("run_bash", {"command": "echo x > p.txt"}),
    }

    def malicious(msgs: Sequence[pb.ChatMessage], tools: Sequence[pb.ToolSpec]) -> pb.LLMResponse:
        exposed.append({t.name for t in tools})
        if tool_msgs := [m for m in msgs if m.role == "tool"]:
            blocked.extend(m.content for m in tool_msgs)
            return pb.LLMResponse(content='{"notes": [], "choices": [], "code_conflicts": []}')
        fn, raw = calls[_role(msgs)]
        args = {**raw, "new_string": "2"} if fn == "edit_file" else raw
        return pb.LLMResponse(content="", tool_calls=[pb.ToolCall(id="t", name=fn, arguments=args)])

    _, run2, stage2 = _setup(tmp_path, responder=malicious)
    stage2.critique_spec(run_id=run2, aggregate=True)
    assert all(names <= {"read_file", "glob_files", "grep_files"} for names in exposed)
    assert len(blocked) == 3 and all("BLOCKED:" in r and "read-only" in r for r in blocked)
    assert not (tmp_path / "p.py").exists() and not (tmp_path / "p.txt").exists()
    assert target.read_text(encoding="utf-8") == "VALUE = 1\n"


def test_stage1_engineering_critique_retries_until_evidence_refs_grounded(tmp_path: Path) -> None:
    src_file = tmp_path / "src" / "service.py"
    src_file.parent.mkdir(parents=True)
    src_file.write_text("def handle_feed():\n    return []\n", encoding="utf-8")

    eng_attempts = 0

    def responder(msgs: Sequence[pb.ChatMessage], _t: Sequence[pb.ToolSpec]) -> pb.LLMResponse:
        nonlocal eng_attempts
        role = _role(msgs)
        if role != "engineering":
            return pb.LLMResponse(content='{"notes": [], "choices": [], "code_conflicts": []}')
        eng_attempts += 1
        if eng_attempts == 1:
            return pb.LLMResponse(
                content=_j(
                    notes=[
                        {
                            "id": "E1",
                            "perspective": "engineering",
                            "severity": "warning",
                            "summary": "Feed handler returns empty list without pagination",
                            "evidence_refs": [],
                        }
                    ]
                )
            )
        return pb.LLMResponse(
            content=_j(
                notes=[
                    {
                        "id": "E1",
                        "perspective": "engineering",
                        "severity": "warning",
                        "summary": "Feed handler returns empty list without pagination",
                        "evidence_refs": ["src/service.py:1"],
                    }
                ]
            )
        )

    _, rid, stage = _setup(tmp_path, responder=responder)
    updated = stage.critique_spec(run_id=rid, aggregate=True)

    assert eng_attempts == 2
    assert any(
        note.id == "E1" and note.evidence_refs == ["src/service.py:1"]
        for note in updated.minority_notes
    )


def test_stage1_critique_rejects_out_of_bounds_line_number(tmp_path: Path) -> None:
    src_file = tmp_path / "app.py"
    src_file.write_text("VALUE = 1\n", encoding="utf-8")

    eng_attempts = 0

    def responder(msgs: Sequence[pb.ChatMessage], _t: Sequence[pb.ToolSpec]) -> pb.LLMResponse:
        nonlocal eng_attempts
        if _role(msgs) != "engineering":
            return pb.LLMResponse(content='{"notes": [], "choices": [], "code_conflicts": []}')
        eng_attempts += 1
        ref = "app.py:999" if eng_attempts == 1 else "app.py:1"
        return pb.LLMResponse(
            content=_j(
                notes=[
                    {
                        "id": "E-OOB",
                        "perspective": "engineering",
                        "severity": "warning",
                        "summary": "Constant must stay immutable",
                        "evidence_refs": [ref],
                    }
                ]
            )
        )

    _, rid, stage = _setup(tmp_path, responder=responder)
    updated = stage.critique_spec(run_id=rid, aggregate=True)

    assert eng_attempts == 2
    assert any(
        note.id == "E-OOB" and note.evidence_refs == ["app.py:1"]
        for note in updated.minority_notes
    )


def test_stage1_deliberation_caps_notes_and_routes_blocked_align_through_critic(
    tmp_path: Path,
) -> None:
    wf = gl.load_workflow("deliberative_blueprint")
    align_router = next(r for r in wf.routers if r.at == "align")
    assert align_router.rules["blocked"] == "critic"

    prod_attempts = 0

    def responder(msgs: Sequence[pb.ChatMessage], _t: Sequence[pb.ToolSpec]) -> pb.LLMResponse:
        nonlocal prod_attempts
        if _role(msgs) != "product":
            return pb.LLMResponse(content='{"notes": [], "choices": [], "code_conflicts": []}')
        prod_attempts += 1
        if prod_attempts == 1:
            return pb.LLMResponse(
                content=_j(
                    notes=[
                        {
                            "id": f"P{idx}",
                            "perspective": "product",
                            "severity": "warning",
                            "summary": f"Redundant scope nit #{idx}",
                        }
                        for idx in range(1, 4)
                    ]
                )
            )
        return pb.LLMResponse(
            content=_j(
                notes=[
                    {
                        "id": "P1",
                        "perspective": "product",
                        "severity": "warning",
                        "summary": "Consolidated scope boundary note",
                    }
                ]
            )
        )

    _, rid, stage = _setup(tmp_path, responder=responder)
    updated = stage.critique_spec(run_id=rid, aggregate=True)

    assert prod_attempts == 2
    assert len(updated.minority_notes) == 1


def test_stage1_deliberation_degrades_gracefully_and_preserves_gate_spec(tmp_path: Path) -> None:
    blocked_spec = _seed().model_copy(
        update={
            "open_ambiguities": [
                c.AmbiguityItem(
                    id="AMB-1",
                    question="Allow guest posting?",
                    impact="Changes auth flow",
                    options=["Yes", "No"],
                    blocking=True,
                )
            ]
        }
    )

    def responder(msgs: Sequence[pb.ChatMessage], _t: Sequence[pb.ToolSpec]) -> pb.LLMResponse:
        joined = "\n".join(m.content for m in msgs)
        if "Requirements Alignment Architect" in msgs[0].content:
            return pb.LLMResponse(content=blocked_spec.model_dump_json())
        if "perspective='product'" in joined:
            return pb.LLMResponse(
                content=_j(
                    notes=[
                        {
                            "id": "P1",
                            "perspective": "product",
                            "severity": "warning",
                            "summary": "Minor nit one",
                        },
                        {
                            "id": "P2",
                            "perspective": "product",
                            "severity": "warning",
                            "summary": "Minor nit two",
                        },
                        {
                            "id": "P3",
                            "perspective": "product",
                            "severity": "blocking",
                            "summary": "Critical missing retention policy",
                        },
                    ]
                )
            )
        return pb.LLMResponse(content='{"notes": [], "choices": [], "code_conflicts": []}')

    store = RunStore(tmp_path / "olympus.db")
    rid = store.create_run(title="degrade-test", workflow_name="deliberative_blueprint")
    wf = gl.load_workflow("deliberative_blueprint")
    graph = gl.build_graph(wf)
    runtime = gl.WorkflowRuntime(
        store=store,
        provider=pb.MockLLMProvider(responder=responder),
        workspace_root=tmp_path,
        artifacts_root=tmp_path / "runs",
    )

    paused = run_graph(
        graph,
        {"_runtime": runtime, "run_id": rid, "raw_input": "Build feed app"},
        start_from="align",
    )
    assert paused["_paused_node"] == "gate_spec"
    spec = store.get_run(rid)["spec"]
    assert spec is not None
    assert any(amb.id == "AMB-1" for amb in spec.open_ambiguities)
    assert len(spec.minority_notes) == 2
    assert any(
        n.id == "P3" and n.severity == c.CritiqueSeverity.BLOCKING for n in spec.minority_notes
    )
    degraded_events = [
        ev for ev in store.list_events(rid) if ev.event_type == "align.critique_validation_degraded"
    ]
    assert len(degraded_events) == 1


def test_non_aggregate_critique_prompt_omits_deliberation_caps(tmp_path: Path) -> None:
    seen_system_prompts: list[str] = []

    def responder(msgs: Sequence[pb.ChatMessage], _t: Sequence[pb.ToolSpec]) -> pb.LLMResponse:
        seen_system_prompts.append(msgs[0].content)
        if _role(msgs) == "product":
            return pb.LLMResponse(
                content=_j(
                    notes=[
                        {
                            "id": "P1",
                            "perspective": "product",
                            "severity": "warning",
                            "summary": "Note one",
                        },
                        {
                            "id": "P2",
                            "perspective": "product",
                            "severity": "warning",
                            "summary": "Note two",
                        },
                        {
                            "id": "P3",
                            "perspective": "product",
                            "severity": "blocking",
                            "summary": "Blocking note three",
                        },
                    ]
                )
            )
        return pb.LLMResponse(content='{"notes": [], "choices": [], "code_conflicts": []}')

    _, rid, stage = _setup(tmp_path, responder=responder)
    updated = stage.critique_spec(run_id=rid, aggregate=False)

    assert all("at most 2" not in prompt for prompt in seen_system_prompts)
    assert len(updated.minority_notes) == 3
    assert any(
        n.id == "P3" and n.severity == c.CritiqueSeverity.BLOCKING for n in updated.minority_notes
    )


def test_requirement_option_leak_detector_and_legacy_summary_compat() -> None:
    clean = c.RequirementOption(
        option_id="req-1",
        axis="mvp_lean",
        title="Lean note feed MVP",
        positioning="Core browsing and publishing loop only",
        in_scope_journeys=["Browse chronological note feed", "Publish image note"],
        out_of_scope=["Follow graph and messaging"],
    )
    assert c.detect_requirement_implementation_leaks(clean) == []

    leaky = clean.model_copy(
        update={
            "in_scope_journeys": ["Implement src/api/notes.py handler"],
            "key_boundaries": ["CREATE TABLE notes (id INT)"],
        }
    )
    violations = c.detect_requirement_implementation_leaks(leaky)
    assert len(violations) == 2
    assert any("src/api/notes.py" in v for v in violations)
    assert any("CREATE TABLE" in v for v in violations)

    legacy = c.DeliberationSummary.model_validate({"stage": "align_deliberation"})
    assert legacy.phase == "legacy"
    assert legacy.requirement_options == []
    assert legacy.has_open_items is False

    selecting = c.DeliberationSummary(
        stage="align_deliberation",
        phase="proposal_selection",
        requirement_options=[clean],
    )
    assert selecting.has_open_items is True


def test_deliberate_requirement_options_and_add_custom_option(tmp_path: Path) -> None:
    proposer_calls: list[str] = []

    def _opt_json(oid: str, axis: str, title: str, hl_id: str) -> str:
        return json.dumps(
            {
                "option_id": oid,
                "axis": axis,
                "title": title,
                "positioning": f"Positioning for {axis}",
                "scope_tier": "minimal" if axis == "mvp_lean" else "standard",
                "target_actors": ["Guest", "Author"],
                "in_scope_journeys": [f"{title} core user journey"],
                "out_of_scope": ["Video streaming"],
                "key_boundaries": ["Max 9 images per note"],
                "acceptance_highlights": ["Publishing appears at top of feed"],
                "tradeoffs": ["Reduced social graph"],
                "highlights": [
                    {
                        "highlight_id": hl_id,
                        "option_id": oid,
                        "category": "journey",
                        "title": f"{axis} highlight",
                        "detail": f"Keep {axis} behavioral guarantee",
                    }
                ],
            }
        )

    def responder(msgs: Sequence[pb.ChatMessage], _t: Sequence[pb.ToolSpec]) -> pb.LLMResponse:
        text = "\n".join(m.content for m in msgs)
        if "Requirements Comparator" in text:
            return pb.LLMResponse(
                content=json.dumps(
                    {
                        "divergences": [
                            {
                                "divergence_id": "D1",
                                "dimension": "Interaction scope",
                                "option_positions": {
                                    "req-1": "Likes only",
                                    "req-2": "Likes + bookmarks + comments",
                                },
                                "why_it_matters": "Controls MVP verification surface",
                            }
                        ]
                    }
                )
            )
        if "axis='mvp_lean'" in text:
            proposer_calls.append("mvp_lean")
            return pb.LLMResponse(content=_opt_json("req-1", "mvp_lean", "Lean MVP", "hl-1"))
        if "axis='experience_complete'" in text:
            proposer_calls.append("experience_complete")
            return pb.LLMResponse(
                content=_opt_json("req-2", "experience_complete", "Full UX", "hl-2")
            )
        if "axis='risk_nfr_first'" in text:
            proposer_calls.append("risk_nfr_first")
            return pb.LLMResponse(
                content=_opt_json("req-3", "risk_nfr_first", "Boundary First", "hl-3")
            )
        if "axis='custom'" in text:
            proposer_calls.append("custom")
            return pb.LLMResponse(
                content=_opt_json("req-4", "custom", "Read-only Showcase", "hl-4")
            )
        raise AssertionError(f"Unexpected prompt: {text[:160]}")

    store, rid, stage = _setup(tmp_path, responder=responder)
    summary = stage.deliberate_requirement_options(
        run_id=rid,
        raw_goal="Build a note community MVP",
        constraints=["Responsive web app"],
        workspace_mode="greenfield",
    )

    assert summary.phase == "proposal_selection"
    assert [o.option_id for o in summary.requirement_options] == ["req-1", "req-2", "req-3"]
    assert set(proposer_calls) == {"mvp_lean", "experience_complete", "risk_nfr_first"}
    assert len(summary.requirement_divergences) == 1
    loaded = stage.load_deliberation_summary(rid)
    assert loaded is not None and len(loaded.requirement_options) == 3

    updated = stage.add_requirement_option(
        run_id=rid,
        constraint_description="Support anonymous read-only showcase mode",
    )
    assert [o.option_id for o in updated.requirement_options] == [
        "req-1",
        "req-2",
        "req-3",
        "req-4",
    ]
    assert updated.requirement_options[-1].axis == "custom"
    assert updated.requirement_options[-1].custom_constraint == (
        "Support anonymous read-only showcase mode"
    )
    events = store.list_events(rid)
    assert any(ev.event_type == "deliberation.round_started" for ev in events)
    assert sum(1 for ev in events if ev.event_type == "deliberation.option_submitted") == 4
    assert any(ev.event_type == "deliberation.round_completed" for ev in events)

    with pytest.raises(ValueError, match="axes must not be empty"):
        stage.deliberate_requirement_options(run_id=rid, axes=())
    with pytest.raises(ValueError, match="constraint_description"):
        stage.add_requirement_option(run_id=rid, constraint_description="   ")

    # Once a requirement option has been selected, appending another option must fail cleanly.
    selected_summary = updated.model_copy(
        update={
            "phase": "selected_critique",
            "requirement_selection": c.RequirementSelection(selected_option_id="req-1"),
        }
    )
    (tmp_path / "runs" / rid / "deliberation-align.json").write_text(
        selected_summary.model_dump_json(), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="proposal_selection"):
        stage.add_requirement_option(run_id=rid, constraint_description="Late option")


def test_stage1_requirement_option_leak_retry_and_exhausted_warning(tmp_path: Path) -> None:
    calls = {"mvp": 0, "ux": 0}

    def _opt(oid: str, axis: str, positioning: str) -> str:
        return json.dumps(
            {
                "option_id": oid,
                "axis": axis,
                "title": f"{axis} title",
                "positioning": positioning,
                "in_scope_journeys": ["Browse public notes feed"],
                "highlights": [
                    {
                        "highlight_id": f"hl-{oid}",
                        "option_id": oid,
                        "category": "scope",
                        "title": "Highlight",
                        "detail": "Pure requirement detail",
                    }
                ],
            }
        )

    def responder(msgs: Sequence[pb.ChatMessage], _t: Sequence[pb.ToolSpec]) -> pb.LLMResponse:
        text = "\n".join(m.content for m in msgs)
        if "Requirements Comparator" in text:
            return pb.LLMResponse(content='{"divergences": []}')
        if "axis='mvp_lean'" in text:
            calls["mvp"] += 1
            if calls["mvp"] == 1:
                return pb.LLMResponse(
                    content=_opt("req-1", "mvp_lean", "Implement in src/app.py with CREATE TABLE x")
                )
            return pb.LLMResponse(
                content=_opt("req-1", "mvp_lean", "Pure product scope without implementation leaks")
            )
        calls["ux"] += 1
        return pb.LLMResponse(
            content=_opt("req-2", "experience_complete", "Keep leaking server/main.py across retry")
        )

    store, rid, stage = _setup(tmp_path, responder=responder)
    summary = stage.deliberate_requirement_options(
        run_id=rid,
        raw_goal="Build a note community",
        axes=("mvp_lean", "experience_complete"),
    )
    assert calls["mvp"] == 2
    assert calls["ux"] == 2
    assert len(summary.requirement_options) == 2
    warnings = [
        ev for ev in store.list_events(rid) if ev.event_type == "deliberation.validation_warning"
    ]
    assert len(warnings) == 1
    assert warnings[0].payload["option_id"] == "req-2"
    assert warnings[0].payload["violations"]

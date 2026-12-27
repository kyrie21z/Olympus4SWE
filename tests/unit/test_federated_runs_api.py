"""Contract tests for Issue #424 (Issue C): federated /api/runs/{run_id} resolution."""

from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi.testclient import TestClient

from olympus.core.contracts import ProjectRecord
from olympus.core.global_store import GlobalStore
from olympus.core.store import RunStore
from olympus.web.server import AriadneApp, create_fastapi_app


def test_federated_runs_api_resolves_project_scoped_runs_and_artifacts(tmp_path: Path) -> None:
    root_ws = tmp_path / "root-ws"
    root_ws.mkdir()
    olympus_home = tmp_path / "olympus-home"

    # Register a project whose runs live in $OLYMPUS_HOME/projects/<project_id>/olympus.db.
    proj_ws = tmp_path / "healthchecks-ws"
    proj_ws.mkdir()
    proj_state = olympus_home / "projects" / "proj-demo01"
    proj_state.mkdir(parents=True)
    global_store = GlobalStore(olympus_home / "global.db")
    global_store.create_project(
        ProjectRecord(
            project_id="proj-demo01",
            slug="healthchecks",
            name="healthchecks",
            root_path=str(proj_ws),
            state_dir=str(proj_state),
            context_path=str(olympus_home / "context" / "projects" / "healthchecks.md"),
        )
    )
    # Also register a project with no olympus.db yet to verify 404 probes do not create files.
    empty_state = olympus_home / "projects" / "proj-empty"
    empty_state.mkdir(parents=True)
    global_store.create_project(
        ProjectRecord(
            project_id="proj-empty",
            slug="empty-proj",
            name="empty-proj",
            root_path=str(tmp_path / "empty-ws"),
            state_dir=str(empty_state),
            context_path=str(olympus_home / "context" / "projects" / "empty.md"),
        )
    )

    proj_store = RunStore(proj_state / "olympus.db")
    proj_run_id = proj_store.create_run(
        title="Healthchecks keyword filtering",
        workflow_name="repo_fast_patch",
        workspace_root=proj_ws,
        run_id="run-0a08a2168c9c",
    )
    report_bytes = b'{"passed": true}\n'
    report_sha = hashlib.sha256(report_bytes).hexdigest()
    art_dir = proj_state / "runs" / proj_run_id / "artifacts" / "verify_product"
    art_dir.mkdir(parents=True)
    (art_dir / "report.json").write_bytes(report_bytes)
    proj_store.append_event(
        run_id=proj_run_id,
        stage="verify",
        event_type="product.verified",
        actor="argus",
        payload={
            "passed": True,
            "evidence_hashes": {"report": report_sha},
        },
    )

    root_store = RunStore(root_ws / ".olympus" / "olympus.db")
    root_run_id = root_store.create_run(
        title="Root workspace run",
        workflow_name="direct_agent",
        workspace_root=root_ws,
        run_id="run-root-only",
    )

    service = AriadneApp(
        store=root_store,
        workspace_root=root_ws,
        artifacts_root=root_ws / ".olympus" / "runs",
        olympus_home=olympus_home,
    )
    client = TestClient(create_fastapi_app(service))

    # 1. Project-scoped run resolves 200 on snapshot, events, stream, and product artifact.
    r_run = client.get(f"/api/runs/{proj_run_id}")
    assert r_run.status_code == 200
    body = r_run.json()
    assert body["ok"] is True
    assert body["projection"]["run_id"] == proj_run_id
    assert body["projection"]["title"] == "Healthchecks keyword filtering"

    r_events = client.get(f"/api/runs/{proj_run_id}/events")
    assert r_events.status_code == 200
    assert r_events.json()["run_id"] == proj_run_id
    assert len(r_events.json()["events"]) >= 1

    r_stream = client.get(f"/api/runs/{proj_run_id}/stream?once=1")
    assert r_stream.status_code == 200
    assert proj_run_id in r_stream.text

    r_art = client.get(f"/api/runs/{proj_run_id}/product-artifact/report")
    assert r_art.status_code == 200
    assert r_art.content == report_bytes

    # 2. Root workspace run keeps working normally.
    r_root = client.get(f"/api/runs/{root_run_id}")
    assert r_root.status_code == 200
    assert r_root.json()["projection"]["run_id"] == root_run_id

    # 3. Missing run returns 404 without creating olympus.db in proj-empty
    #    or holding open WAL/SHM reader handles on active project stores (P1-1 regression).
    wconn = proj_store._connect()
    try:
        wconn.execute("BEGIN IMMEDIATE")
        wconn.execute(
            "UPDATE runs SET title = title WHERE run_id = ?",
            (proj_run_id,),
        )
        wconn.commit()
        r_missing = client.get("/api/runs/run-does-not-exist")
        assert r_missing.status_code == 404
    finally:
        wconn.close()
    assert not (empty_state / "olympus.db").exists()
    assert not (empty_state / "olympus.db-wal").exists()
    assert not (proj_state / "olympus.db-wal").exists()
    assert not (proj_state / "olympus.db-shm").exists()


def _set_run_timestamps(store: RunStore, run_id: str, *, ts: str) -> None:
    conn = store._connect()
    try:
        conn.execute(
            "UPDATE runs SET created_at = ?, updated_at = ? WHERE run_id = ?",
            (ts, ts, run_id),
        )
        conn.commit()
    finally:
        conn.close()


def _register_project(
    global_store: GlobalStore,
    olympus_home: Path,
    *,
    project_id: str,
    slug: str,
    root_path: Path,
    state_dir: Path,
) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    global_store.create_project(
        ProjectRecord(
            project_id=project_id,
            slug=slug,
            name=slug,
            root_path=str(root_path),
            state_dir=str(state_dir),
            context_path=str(olympus_home / "context" / "projects" / f"{slug}.md"),
        )
    )


def test_federated_board_merges_same_root_workspaces_counts_filters_and_sorting(
    tmp_path: Path,
) -> None:
    """Issue #438: Board (/api/runs, /api/workspaces) federates project DBs and merges root_path."""
    from olympus.core.contracts import RunStatus

    olympus_home = tmp_path / "olympus-home"
    shared_ws = tmp_path / "tier3-healthchecks"
    second_ws = tmp_path / "second-repo"
    third_ws = tmp_path / "third-unregistered"
    for folder in (shared_ws, second_ws, third_ws):
        folder.mkdir()

    root_store = RunStore(shared_ws / ".olympus" / "olympus.db")
    demo_run_id = root_store.create_run(
        title="Unbound demo run", workflow_name="product_blueprint", run_id="run-demo-unbound"
    )
    _set_run_timestamps(root_store, demo_run_id, ts="2026-12-20T00:00:00+00:00")
    dup_root_id = root_store.create_run(
        title="Canonical root duplicate",
        workflow_name="repo_fast_patch",
        workspace_root=shared_ws,
        run_id="run-shared-dup",
    )
    _set_run_timestamps(root_store, dup_root_id, ts="2026-12-21T00:00:00+00:00")

    proj1_state = olympus_home / "projects" / "proj-e2a18df64411"
    proj2_state = olympus_home / "projects" / "proj-second"
    empty_state = olympus_home / "projects" / "proj-empty"
    global_store = GlobalStore(olympus_home / "global.db")
    _register_project(
        global_store,
        olympus_home,
        project_id="proj-e2a18df64411",
        slug="healthchecks",
        root_path=shared_ws,
        state_dir=proj1_state,
    )
    _register_project(
        global_store,
        olympus_home,
        project_id="proj-second",
        slug="second-repo",
        root_path=second_ws,
        state_dir=proj2_state,
    )
    _register_project(
        global_store,
        olympus_home,
        project_id="proj-empty",
        slug="empty",
        root_path=tmp_path / "nonexistent-empty",
        state_dir=empty_state,
    )

    proj1_store = RunStore(proj1_state / "olympus.db")
    proj1_alias_ws_id = str(
        proj1_store.register_workspace(
            name="healthchecks", root_path=shared_ws, is_git_repo=False, default_branch=None
        )["workspace_id"]
    )
    proj1_store.create_run(
        title="Shadow project duplicate",
        workflow_name="repo_fast_patch",
        workspace_root=shared_ws,
        run_id="run-shared-dup",
    )

    run_agent = proj1_store.create_run(
        title="Healthchecks active run",
        workflow_name="repo_fast_patch",
        workspace_root=shared_ws,
        run_id="run-proj-agent",
    )
    proj1_store.set_run_status(run_agent, RunStatus.RUNNING)
    _set_run_timestamps(proj1_store, run_agent, ts="2026-12-23T05:00:00+00:00")

    run_human = proj1_store.create_run(
        title="Healthchecks waiting ruling",
        workflow_name="product_blueprint",
        workspace_root=shared_ws,
        run_id="run-proj-human",
    )
    proj1_store.set_run_status(run_human, RunStatus.PAUSED)
    proj1_store.append_event(
        run_id=run_human,
        stage="align",
        event_type="clarification.requested",
        actor="prometheus",
        payload={"questions": ["Which endpoint?"]},
    )
    _set_run_timestamps(proj1_store, run_human, ts="2026-12-23T04:00:00+00:00")

    run_alias = proj1_store.create_run(
        title="Healthchecks bound to alias workspace_id",
        workflow_name="repo_fast_patch",
        workspace_id=proj1_alias_ws_id,
        workspace_root=shared_ws,
        run_id="run-proj-alias",
    )
    proj1_store.set_run_status(run_alias, RunStatus.RUNNING)
    _set_run_timestamps(proj1_store, run_alias, ts="2026-12-23T03:30:00+00:00")

    run_archived = proj1_store.create_run(
        title="Healthchecks cancelled run",
        workflow_name="repo_fast_patch",
        workspace_root=shared_ws,
        run_id="run-proj-archived",
    )
    proj1_store.set_run_status(run_archived, RunStatus.CANCELLED)

    proj2_store = RunStore(proj2_state / "olympus.db")
    run_second = proj2_store.create_run(
        title="Second repo active run",
        workflow_name="repo_fast_patch",
        workspace_root=second_ws,
        run_id="run-second-active",
    )
    proj2_store.set_run_status(run_second, RunStatus.RUNNING)
    _set_run_timestamps(proj2_store, run_second, ts="2026-12-23T02:30:00+00:00")

    proj3_state = olympus_home / "projects" / "proj-unregistered"
    proj3_state.mkdir(parents=True)
    proj3_store = RunStore(proj3_state / "olympus.db")
    proj3_ws = proj3_store.register_workspace(
        name="third-unregistered", root_path=third_ws, is_git_repo=False, default_branch=None
    )
    run_third = proj3_store.create_run(
        title="Unregistered project run",
        workflow_name="repo_fast_patch",
        workspace_id=str(proj3_ws["workspace_id"]),
        workspace_root=third_ws,
        run_id="run-third-disk",
    )
    proj3_store.set_run_status(run_third, RunStatus.RUNNING)
    _set_run_timestamps(proj3_store, run_third, ts="2026-12-22T00:00:00+00:00")

    service = AriadneApp(
        store=root_store,
        workspace_root=shared_ws,
        artifacts_root=shared_ws / ".olympus" / "runs",
        olympus_home=olympus_home,
    )
    canonical_ws_id = service.default_workspace_id
    assert canonical_ws_id is not None and canonical_ws_id != proj1_alias_ws_id
    client = TestClient(create_fastapi_app(service))

    ws_resp = client.get("/api/workspaces")
    assert ws_resp.status_code == 200
    ws_items = ws_resp.json()["workspaces"]
    ws_by_root = {item["root_path"]: item for item in ws_items}
    assert len(ws_items) == 3
    shared_item = ws_by_root[str(shared_ws.resolve())]
    assert shared_item["workspace_id"] == canonical_ws_id
    assert shared_item["name"] == "tier3-healthchecks"
    assert shared_item["active_oracle_count"] == 3
    assert shared_item["pending_ruling_count"] == 1
    assert ws_by_root[str(second_ws.resolve())]["workspace_id"] == "proj-second"
    assert ws_by_root[str(second_ws.resolve())]["active_oracle_count"] == 1
    assert ws_by_root[str(third_ws.resolve())]["active_oracle_count"] == 1

    all_body = client.get("/api/runs").json()
    all_ids = [r["run_id"] for r in all_body["runs"]]
    expected_all_ids = [
        "run-proj-agent",
        "run-proj-human",
        "run-proj-alias",
        "run-second-active",
        "run-third-disk",
        "run-shared-dup",
        "run-demo-unbound",
    ]
    assert all_ids == expected_all_ids
    assert [r["run_id"] for r in service.list_runs_payload(limit=None)["runs"]] == expected_all_ids
    assert all_body["pending_ruling_total"] == 1
    assert next(r for r in all_body["runs"] if r["run_id"] == "run-shared-dup")["title"] == (
        "Canonical root duplicate"
    )
    alias_card = next(r for r in all_body["runs"] if r["run_id"] == "run-proj-alias")
    assert (alias_card["workspace_id"], alias_card["workspace_name"]) == (
        canonical_ws_id,
        "tier3-healthchecks",
    )

    for query_ws_id in (canonical_ws_id, proj1_alias_ws_id):
        f_body = client.get("/api/runs", params={"workspace_id": query_ws_id}).json()
        assert f_body["active_workspace_id"] == canonical_ws_id
        assert [r["run_id"] for r in f_body["runs"]] == [
            "run-proj-agent",
            "run-proj-human",
            "run-proj-alias",
            "run-shared-dup",
        ]
        assert f_body["pending_ruling_total"] == 1
        assert all(r["workspace_id"] == canonical_ws_id for r in f_body["runs"])

    archived = client.get(
        "/api/runs", params={"workspace_id": canonical_ws_id, "include_archived": "true"}
    ).json()
    assert "run-proj-archived" in [r["run_id"] for r in archived["runs"]]

    limited_active = client.get(
        "/api/runs", params={"limit": 2, "include_archived": "true"}
    ).json()
    assert [r["run_id"] for r in limited_active["runs"]] == expected_all_ids
    assert limited_active["pending_ruling_total"] == 1

    limited_agent = client.get("/api/runs", params={"ball_holder": "agent", "limit": 2}).json()
    assert [r["run_id"] for r in limited_agent["runs"]] == ["run-proj-agent", "run-proj-alias"]
    assert limited_agent["pending_ruling_total"] == 1

    for run_id in all_ids:
        detail = client.get(f"/api/runs/{run_id}")
        assert detail.status_code == 200
        assert detail.json()["projection"]["run_id"] == run_id

    scope_second = service.prepare_run_scope(
        workspace_id="proj-second",
        workspace_root=None,
        workspace_mode="brownfield",
        task_type="fix",
        base_ref=None,
        scope_paths=None,
    )
    assert scope_second.workspace_root == second_ws.resolve()
    scope_alias = service.prepare_run_scope(
        workspace_id=proj1_alias_ws_id,
        workspace_root=None,
        workspace_mode="brownfield",
        task_type="fix",
        base_ref=None,
        scope_paths=None,
    )
    assert (scope_alias.workspace_id, scope_alias.workspace_root) == (
        canonical_ws_id,
        shared_ws.resolve(),
    )
    assert not (empty_state / "olympus.db").exists()


def test_federated_board_sse_stream_and_readonly_change_token(tmp_path: Path) -> None:
    """Issue #438: /api/board/stream and board_change_token track federated project DB updates."""
    olympus_home = tmp_path / "olympus-home"
    shared_ws = tmp_path / "tier3-healthchecks"
    shared_ws.mkdir()
    proj_state = olympus_home / "projects" / "proj-live"
    empty_state = olympus_home / "projects" / "proj-empty"
    global_store = GlobalStore(olympus_home / "global.db")
    _register_project(
        global_store,
        olympus_home,
        project_id="proj-live",
        slug="live",
        root_path=shared_ws,
        state_dir=proj_state,
    )
    _register_project(
        global_store,
        olympus_home,
        project_id="proj-empty",
        slug="empty",
        root_path=tmp_path / "empty-ws",
        state_dir=empty_state,
    )

    root_store = RunStore(shared_ws / ".olympus" / "olympus.db")
    proj_store = RunStore(proj_state / "olympus.db")
    first_run = proj_store.create_run(
        title="Initial federated run",
        workflow_name="repo_fast_patch",
        workspace_root=shared_ws,
        run_id="run-sse-initial",
    )

    service = AriadneApp(
        store=root_store,
        workspace_root=shared_ws,
        artifacts_root=shared_ws / ".olympus" / "runs",
        olympus_home=olympus_home,
    )
    ws_id = service.default_workspace_id
    assert ws_id is not None
    client = TestClient(create_fastapi_app(service))

    stream_resp = client.get(f"/api/board/stream?once=1&workspace_id={ws_id}")
    assert stream_resp.status_code == 200
    assert first_run in stream_resp.text

    token_before = service.board_change_token(workspace_id=ws_id)
    assert token_before == service.board_change_token(workspace_id=ws_id)
    proj_store.append_event(
        run_id=first_run,
        stage="align",
        event_type="run.note",
        actor="prometheus",
        payload={"msg": "progress"},
    )
    token_after_event = service.board_change_token(workspace_id=ws_id)
    assert token_after_event != token_before

    late_state = olympus_home / "projects" / "proj-late"
    late_state.mkdir(parents=True)
    RunStore(late_state / "olympus.db").create_run(
        title="Late discovered run",
        workflow_name="repo_fast_patch",
        workspace_root=shared_ws,
        run_id="run-sse-late",
    )
    assert service.board_change_token(workspace_id=ws_id) != token_after_event

    assert not (empty_state / "olympus.db").exists()
    assert not (proj_state / "olympus.db-wal").exists()
    assert not (proj_state / "olympus.db-shm").exists()
    assert not (late_state / "olympus.db-wal").exists()
    assert not (late_state / "olympus.db-shm").exists()


def test_federated_run_commands_approve_pause_resume_revise_and_root_isolation(
    tmp_path: Path,
) -> None:
    """Issue #516: POST /api/runs/{run_id}/command routes federated runs to their project DB."""
    from olympus.core.contracts import (
        AmbiguityItem,
        ApprovalTarget,
        GoalSpec,
        RequirementItem,
        RunStatus,
    )

    root_ws = tmp_path / "root-ws"
    root_ws.mkdir()
    proj_ws = tmp_path / "blacknote-v2"
    proj_ws.mkdir()
    olympus_home = tmp_path / "olympus-home"

    proj_state = olympus_home / "projects" / "proj-blacknote"
    empty_state = olympus_home / "projects" / "proj-empty"
    global_store = GlobalStore(olympus_home / "global.db")
    _register_project(
        global_store,
        olympus_home,
        project_id="proj-blacknote",
        slug="blacknote-v2",
        root_path=proj_ws,
        state_dir=proj_state,
    )
    _register_project(
        global_store,
        olympus_home,
        project_id="proj-empty",
        slug="empty-proj",
        root_path=tmp_path / "empty-ws",
        state_dir=empty_state,
    )

    root_store = RunStore(root_ws / ".olympus" / "olympus.db")
    root_run_id = root_store.create_run(
        title="Root workspace run",
        workflow_name="full_sdlc_tdd",
        workspace_root=root_ws,
        run_id="run-root-untouched",
    )
    root_rev_before = root_store.get_run(root_run_id)["state_revision"]
    root_runs_before = {r["run_id"] for r in root_store.list_runs(limit=None)}

    proj_store = RunStore(proj_state / "olympus.db")
    fed_run_id = proj_store.create_run(
        title="blacknote-v2 Stage 1 align",
        workflow_name="product_blueprint",
        workspace_root=proj_ws,
        run_id="run-f37cac33001a",
    )
    draft_spec = GoalSpec(
        spec_id="spec-blacknote-v3",
        version=3,
        goal="Build blacknote-v2 minimalist technical note community.",
        requirements=[
            RequirementItem(
                id="REQ-1",
                description="Render minimalist black-and-white card stream with Markdown detail.",
                acceptance_criteria=["Cards render with high-contrast monochrome layout"],
            )
        ],
        out_of_scope=["Email notifications"],
        constraints=["Single SQLite persistence file"],
        open_ambiguities=[
            AmbiguityItem(
                id="AMB-1",
                question="Should anonymous users be allowed to bookmark notes?",
                impact="Affects auth guard on bookmark API",
                options=["Require login", "Allow local storage"],
                default_assumption="Require login",
                blocking=True,
                answer=None,
            )
        ],
    )
    proj_store.save_spec(fed_run_id, draft_spec)
    proj_store.set_run_status(fed_run_id, RunStatus.AWAITING_HUMAN)

    service = AriadneApp(
        store=root_store,
        workspace_root=root_ws,
        artifacts_root=root_ws / ".olympus" / "runs",
        olympus_home=olympus_home,
    )
    with TestClient(create_fastapi_app(service)) as client:
        # 1. Blocking ambiguity rejects approve_spec when accept_risk=False (400, not 404).
        snap = proj_store.get_run(fed_run_id)
        r_blocked = client.post(
            f"/api/runs/{fed_run_id}/command",
            json={
                "action": "approve_spec",
                "accept_risk": False,
                "expected_state_revision": snap["state_revision"],
                "target_hash": draft_spec.content_hash,
                "auto_advance": False,
            },
        )
        assert r_blocked.status_code == 400

        # 2. approve_spec with accept_risk=True + reason succeeds and persists to project DB.
        approve_body = {
            "action": "approve_spec",
            "accept_risk": True,
            "reason": "MVP scope confirmed with business; accept open ambiguity.",
            "expected_state_revision": snap["state_revision"],
            "target_hash": draft_spec.content_hash,
            "operation_id": "op-fed-approve-risk-1",
            "auto_advance": False,
        }
        r_approve = client.post(f"/api/runs/{fed_run_id}/command", json=approve_body)
        assert r_approve.status_code == 200
        approve_json = r_approve.json()
        assert approve_json["ok"] is True
        assert approve_json["projection"]["run_id"] == fed_run_id
        approved_spec = proj_store.get_run(fed_run_id)["spec"]
        assert approved_spec is not None
        assert proj_store.is_approved(
            run_id=fed_run_id,
            target=ApprovalTarget.GOAL_SPEC,
            target_id=approved_spec.spec_id,
            target_hash=approved_spec.content_hash,
        )
        rev_after_approve = proj_store.get_run(fed_run_id)["state_revision"]
        assert rev_after_approve > snap["state_revision"]

        # 3. Idempotent replay returns deduplicated=True without bumping state_revision.
        r_replay = client.post(f"/api/runs/{fed_run_id}/command", json=approve_body)
        assert r_replay.status_code == 200
        assert r_replay.json()["command_result"].get("deduplicated") is True
        assert proj_store.get_run(fed_run_id)["state_revision"] == rev_after_approve

        # 4. Stale expected_state_revision yields 409 Conflict with federated projection.
        r_conflict = client.post(
            f"/api/runs/{fed_run_id}/command",
            json={
                "action": "pause",
                "expected_state_revision": 0,
                "operation_id": "op-fed-stale-pause",
                "auto_advance": False,
            },
        )
        assert r_conflict.status_code == 409
        assert r_conflict.json()["projection"]["run_id"] == fed_run_id

        # 5. pause and resume mutate project DB only.
        r_pause = client.post(
            f"/api/runs/{fed_run_id}/command",
            json={
                "action": "pause",
                "expected_state_revision": rev_after_approve,
                "operation_id": "op-fed-pause-1",
                "auto_advance": False,
            },
        )
        assert r_pause.status_code == 200
        assert proj_store.get_run(fed_run_id)["status"] == RunStatus.PAUSED
        assert r_pause.json()["projection"]["status"] == "paused"

        rev_after_pause = proj_store.get_run(fed_run_id)["state_revision"]
        r_resume = client.post(
            f"/api/runs/{fed_run_id}/command",
            json={
                "action": "resume",
                "expected_state_revision": rev_after_pause,
                "operation_id": "op-fed-resume-1",
                "auto_advance": False,
            },
        )
        assert r_resume.status_code == 200
        assert proj_store.get_run(fed_run_id)["status"] == RunStatus.RUNNING
        assert r_resume.json()["projection"]["status"] == "running"

        # 6. request_revision (from awaiting_human) records run.revision_requested in project DB.
        proj_store.set_run_status(fed_run_id, RunStatus.AWAITING_HUMAN)
        rev_before_revise = proj_store.get_run(fed_run_id)["state_revision"]
        r_revise = client.post(
            f"/api/runs/{fed_run_id}/command",
            json={
                "action": "request_revision",
                "feedback": "Tighten tag filtering acceptance criteria.",
                "expected_state_revision": rev_before_revise,
                "operation_id": "op-fed-revise-1",
                "auto_advance": False,
            },
        )
        assert r_revise.status_code == 200
        proj_event_types = [e.event_type for e in proj_store.list_events(fed_run_id)]
        assert "run.revision_requested" in proj_event_types

        # 7. approve_plan + promote_to_execute persist in project DB.
        from olympus.core.contracts import AcceptanceCheck, CheckKind, TaskNode, TaskPlan

        plan = TaskPlan(
            plan_id="plan-blacknote-1",
            spec_id=approved_spec.spec_id,
            spec_hash=approved_spec.content_hash,
            tasks=[
                TaskNode(
                    task_id="T1",
                    title="Scaffold app",
                    objective="Create initial app entrypoint",
                    write_scope=["app.py"],
                    acceptance_checks=[
                        AcceptanceCheck(
                            id="AC-1",
                            kind=CheckKind.COMMAND,
                            description="Smoke tests pass",
                            command="pytest -q",
                        )
                    ],
                    requirement_refs=["REQ-1"],
                )
            ],
        )
        proj_store.save_plan(fed_run_id, plan)
        proj_store.set_run_status(fed_run_id, RunStatus.AWAITING_HUMAN)
        rev_before_plan = proj_store.get_run(fed_run_id)["state_revision"]
        r_approve_plan = client.post(
            f"/api/runs/{fed_run_id}/command",
            json={
                "action": "approve_plan",
                "expected_state_revision": rev_before_plan,
                "target_hash": plan.content_hash,
                "operation_id": "op-fed-approve-plan-1",
                "auto_advance": False,
            },
        )
        assert r_approve_plan.status_code == 200
        proj_store.set_run_status(fed_run_id, RunStatus.COMPLETED)
        rev_before_promote = proj_store.get_run(fed_run_id)["state_revision"]
        r_promote = client.post(
            f"/api/runs/{fed_run_id}/command",
            json={
                "action": "promote_to_execute",
                "workflow_name": "full_sdlc_tdd",
                "expected_state_revision": rev_before_promote,
                "operation_id": "op-fed-promote-1",
                "auto_advance": False,
            },
        )
        assert r_promote.status_code == 200
        assert proj_store.get_run(fed_run_id)["workflow_name"] == "full_sdlc_tdd"

        # 8. Unknown run_id returns 404 without creating empty project DBs.
        r_missing = client.post(
            "/api/runs/run-does-not-exist/command",
            json={"action": "pause", "auto_advance": False},
        )
        assert r_missing.status_code == 404

    # Root DB remains completely isolated and unpolluted; empty project DB was never created.
    assert {r["run_id"] for r in root_store.list_runs(limit=None)} == root_runs_before
    assert root_store.get_run(root_run_id)["state_revision"] == root_rev_before
    assert not (empty_state / "olympus.db").exists()


def test_federated_supervised_command_dispatches_project_supervisor_and_cleans_up(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    """Issue #516: supervised federated runs dispatch via per-project supervisor."""
    import pytest

    from olympus.core.contracts import GoalSpec, RequirementItem, RunStatus
    from olympus.web.supervisor import RunSupervisor

    mp = monkeypatch
    assert isinstance(mp, pytest.MonkeyPatch)

    root_ws = tmp_path / "root-ws"
    root_ws.mkdir()
    proj_ws = tmp_path / "proj-alpha-ws"
    proj_ws.mkdir()
    olympus_home = tmp_path / "olympus-home"
    proj_state = olympus_home / "projects" / "proj-alpha"
    global_store = GlobalStore(olympus_home / "global.db")
    _register_project(
        global_store,
        olympus_home,
        project_id="proj-alpha",
        slug="alpha",
        root_path=proj_ws,
        state_dir=proj_state,
    )

    root_store = RunStore(root_ws / ".olympus" / "olympus.db")
    proj_store = RunStore(proj_state / "olympus.db")
    fed_run_id = proj_store.create_run(
        title="Supervised federated run",
        workflow_name="full_sdlc_tdd",
        workspace_root=proj_ws,
        run_id="run-fed-supervised-1",
    )
    proj_store.append_event(
        run_id=fed_run_id,
        stage="graph",
        event_type="workflow.started",
        actor="supervisor",
        payload={"workflow": "full_sdlc_tdd"},
    )
    spec = GoalSpec(
        spec_id="spec-alpha-1",
        version=1,
        goal="Ship alpha API.",
        requirements=[
            RequirementItem(
                id="REQ-1",
                description="Expose health endpoint.",
                acceptance_criteria=["Returns 200 OK"],
            )
        ],
        out_of_scope=[],
        constraints=[],
        open_ambiguities=[],
    )
    proj_store.save_spec(fed_run_id, spec)
    proj_store.set_run_status(fed_run_id, RunStatus.AWAITING_HUMAN)

    dispatches: list[tuple[str, Path, Path, Path, str]] = []

    def fake_resume(
        self_sup: RunSupervisor, run_id: str, *, sync: bool = False
    ) -> dict[str, object]:
        dispatches.append(
            (
                "resume",
                self_sup.store.db_path.resolve(),
                self_sup.workspace_root,
                self_sup.artifacts_root,
                run_id,
            )
        )
        return {"run_id": run_id, "workflow": "full_sdlc_tdd", "status": "running"}

    def fake_revise(
        self_sup: RunSupervisor, run_id: str, *, feedback: str, sync: bool = False
    ) -> dict[str, object]:
        dispatches.append(
            (
                "revise",
                self_sup.store.db_path.resolve(),
                self_sup.workspace_root,
                self_sup.artifacts_root,
                run_id,
            )
        )
        return {"run_id": run_id, "workflow": "full_sdlc_tdd", "status": "running"}

    def fake_cancel(self_sup: RunSupervisor, run_id: str, *, reason: str) -> None:
        dispatches.append(
            (
                "cancel",
                self_sup.store.db_path.resolve(),
                self_sup.workspace_root,
                self_sup.artifacts_root,
                run_id,
            )
        )

    mp.setattr(RunSupervisor, "resume_run", fake_resume)
    mp.setattr(RunSupervisor, "revise_run", fake_revise)
    mp.setattr(RunSupervisor, "cancel_active_turns", fake_cancel)

    service = AriadneApp(
        store=root_store,
        workspace_root=root_ws,
        artifacts_root=root_ws / ".olympus" / "runs",
        olympus_home=olympus_home,
    )
    expected_db = (proj_state / "olympus.db").resolve()
    expected_artifacts = (proj_state / "runs").resolve()

    with TestClient(create_fastapi_app(service)) as client:
        # Read-only GET must not eagerly allocate a project supervisor.
        r_get = client.get(f"/api/runs/{fed_run_id}")
        assert r_get.status_code == 200
        assert service._project_supervisors == {}

        # approve_spec with auto_advance=True resumes via per-project supervisor.
        snap = proj_store.get_run(fed_run_id)
        r_approve = client.post(
            f"/api/runs/{fed_run_id}/command",
            json={
                "action": "approve_spec",
                "expected_state_revision": snap["state_revision"],
                "target_hash": spec.content_hash,
                "operation_id": "op-sup-approve-1",
                "auto_advance": True,
            },
        )
        assert r_approve.status_code == 200
        assert r_approve.json()["command_result"]["workflow"]["status"] == "running"
        assert dispatches[-1] == (
            "resume",
            expected_db,
            proj_ws.resolve(),
            expected_artifacts,
            fed_run_id,
        )
        assert expected_db in service._project_supervisors

        # request_revision with auto_advance=True uses the same cached project supervisor.
        rev_after_approve = proj_store.get_run(fed_run_id)["state_revision"]
        r_revise = client.post(
            f"/api/runs/{fed_run_id}/command",
            json={
                "action": "request_revision",
                "feedback": "Add latency SLO",
                "expected_state_revision": rev_after_approve,
                "operation_id": "op-sup-revise-1",
                "auto_advance": True,
            },
        )
        assert r_revise.status_code == 200
        assert r_revise.json()["command_result"]["workflow"]["status"] == "running"
        assert dispatches[-1] == (
            "revise",
            expected_db,
            proj_ws.resolve(),
            expected_artifacts,
            fed_run_id,
        )

        # pause cancels active turns on the per-project supervisor.
        rev_after_revise = proj_store.get_run(fed_run_id)["state_revision"]
        r_pause = client.post(
            f"/api/runs/{fed_run_id}/command",
            json={
                "action": "pause",
                "expected_state_revision": rev_after_revise,
                "operation_id": "op-sup-pause-1",
            },
        )
        assert r_pause.status_code == 200
        assert dispatches[-1] == (
            "cancel",
            expected_db,
            proj_ws.resolve(),
            expected_artifacts,
            fed_run_id,
        )

        # Live activity snapshot resolves federated project supervisor previews.
        proj_sup = service._project_supervisors[expected_db]
        proj_sup.live_activity.update(fed_run_id, "T1", 1, "Running pytest", replace=True)
        assert service.live_activity_snapshot(fed_run_id) == {
            "T1": {"attempt": 1, "preview": "Running pytest"}
        }

    # Lifespan shutdown cleans up and clears cached per-project supervisors.
    assert service._project_supervisors == {}

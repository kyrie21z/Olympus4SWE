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

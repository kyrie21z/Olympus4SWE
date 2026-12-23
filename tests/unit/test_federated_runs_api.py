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

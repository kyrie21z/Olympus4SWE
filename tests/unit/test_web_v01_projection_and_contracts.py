"""v0.1 read-only projection contracts: whitelists, post-DAG rounds, artifacts."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from olympus.core.contracts import (
    AcceptanceCheck,
    ApprovalDecision,
    ApprovalRecord,
    ApprovalTarget,
    CheckKind,
    GoalSpec,
    RequirementItem,
    RunStatus,
    SpecStatus,
    TaskNode,
    TaskPlan,
    TaskStatus,
)
from olympus.core.store import RunStore
from olympus.web.projection import build_run_projection
from olympus.web.schemas import RunProjection
from olympus.web.server import AriadneApp, create_fastapi_app


def _seed_approved_run(
    store: RunStore,
    *,
    status: RunStatus = RunStatus.AWAITING_HUMAN,
    task_status: TaskStatus = TaskStatus.ACCEPTED,
) -> str:
    run_id = store.create_run(
        title="Ariadne v0.1 contract run",
        workflow_name="full_sdlc_tdd",
        provider_config={"provider": "mock"},
    )
    spec = GoalSpec(
        spec_id="spec-v01",
        version=1,
        goal="交付一个可被端到端验证的候补递补服务。",
        requirements=[
            RequirementItem(
                id="R1",
                description="取消报名后自动递补最早的有效候补者",
                acceptance_criteria=["递补在同一事务内完成"],
                source_ref="REQ-V01",
            )
        ],
        status=SpecStatus.CONFIRMED,
    )
    store.save_spec(run_id, spec, actor="align")
    store.record_approval(
        ApprovalRecord(
            run_id=run_id,
            target=ApprovalTarget.GOAL_SPEC,
            target_id=spec.spec_id,
            target_hash=spec.content_hash,
            approver="zeus",
            decision=ApprovalDecision.APPROVED,
            reason="spec confirmed",
        )
    )
    plan = TaskPlan(
        plan_id="plan-v01",
        spec_id=spec.spec_id,
        spec_hash=spec.content_hash,
        version=1,
        tasks=[
            TaskNode(
                task_id="T01",
                title="递补服务",
                objective="实现事务内递补。",
                requirement_refs=["R1"],
                write_scope=["src/waitlist/service.py"],
                acceptance_checks=[
                    AcceptanceCheck(
                        id="T01-cmd",
                        kind=CheckKind.COMMAND,
                        description="运行递补单测",
                        command="pytest tests/test_waitlist.py -q",
                        passed=True,
                    )
                ],
                status=task_status,
                attempt=1,
            )
        ],
    )
    store.save_plan(run_id, plan, actor="orchestrate")
    store.record_approval(
        ApprovalRecord(
            run_id=run_id,
            target=ApprovalTarget.TASK_PLAN,
            target_id=plan.plan_id,
            target_hash=plan.content_hash,
            approver="zeus",
            decision=ApprovalDecision.APPROVED,
            reason="plan approved",
        )
    )
    store.set_run_status(run_id, status, actor="chronos", stage="verify")
    return run_id


def _append_product_verified(
    store: RunStore, run_id: str, *, passed: bool, extra: dict[str, object] | None = None
) -> None:
    payload: dict[str, object] = {
        "passed": passed,
        "summary": "产品端到端验证通过" if passed else "产品端到端验证未通过",
        "failures": [] if passed else ["boot.log 显示启动失败"],
        "report_path": "/tmp/secret/report.json",
        "boot_log_path": "/tmp/secret/boot.log",
        "screenshot_path": None,
        "checks": [
            {
                "name": "http_boot",
                "status": "passed" if passed else "failed",
                "detail": "GET / 200",
                "port": 8123,
                "unexpected": {"nested": True},
            }
        ],
        "unexpected_top_level": "ignored",
    }
    if extra:
        payload.update(extra)
    store.append_event(
        run_id=run_id, stage="verify", event_type="product.verified", actor="chronos",
        payload=payload,
    )


def test_product_verification_and_post_dag_whitelists_drop_unknown_fields(
    tmp_path: Path,
) -> None:
    store = RunStore(tmp_path / "runs.db")
    run_id = _seed_approved_run(store)
    verify_dir = tmp_path / ".olympus" / "runs" / run_id / "artifacts" / "verify_product"
    verify_dir.mkdir(parents=True)
    (verify_dir / "report.json").write_text('{"ok": true}', encoding="utf-8")

    _append_product_verified(store, run_id, passed=False)
    store.append_event(
        run_id=run_id,
        stage="verify",
        event_type="post_dag.repro_rechecked",
        actor="chronos",
        payload={
            "repair_round": 1,
            "checked_count": 2,
            "still_failing_count": 1,
            "unexpected": "ignored",
        },
    )
    store.append_event(
        run_id=run_id,
        stage="verify",
        event_type="review.verdict_recorded",
        actor="argus",
        payload={
            "task_id": "post-dag",
            "attempt": 1,
            "review_cycle": 1,
            "passed": False,
            "important_count": 1,
            "nit_count": 0,
            "unexpected": 42,
        },
    )

    projection = build_run_projection(store, tmp_path, run_id)
    RunProjection.model_validate(projection)

    acceptance = projection["delivery_acceptance"]
    assert acceptance is not None
    verification = acceptance["product_verification"]
    assert verification["passed"] is False
    assert verification["failures"] == ["boot.log 显示启动失败"]
    assert verification["checks"] == [
        {"name": "http_boot", "status": "failed", "detail": "GET / 200", "port": 8123}
    ]
    assert verification["has_report"] is True
    assert verification["has_boot_log"] is False
    assert verification["has_screenshot"] is False
    assert "/tmp/secret" not in json.dumps(verification, ensure_ascii=False)

    outputs = [item for item in projection["key_outputs"] if item["artifact_id"] == "product"]
    assert outputs and outputs[0]["kind"] == "verification"
    assert outputs[0]["current"] is False
    assert outputs[0]["detail_available"] is False
    assert "未通过" in outputs[0]["summary"]

    post_dag = projection["post_dag"]
    assert post_dag is not None
    assert post_dag["total_rounds"] == 3
    assert [row["sequence"] for row in post_dag["rounds"]] == [1, 2, 3]
    assert [row["phase"] for row in post_dag["rounds"]] == ["verify", "recheck", "review"]
    assert post_dag["rounds"][1]["repro_checked"] == 2
    assert post_dag["rounds"][1]["repro_failed"] == 1
    assert post_dag["status"] == "awaiting_human"


def test_post_dag_sequences_stay_monotonic_across_human_resume(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "runs.db")
    run_id = _seed_approved_run(store)
    for repair_round, event_type in (
        (1, "post_dag.repair_turn_completed"),
        (2, "post_dag.repair_applied"),
    ):
        store.append_event(
            run_id=run_id,
            stage="orchestrate",
            event_type=event_type,
            actor="chronos",
            payload={
                "repair_round": repair_round,
                "completed": True,
                "stop_reason": "done",
                "changed_paths": ["src/waitlist/service.py"],
            },
        )
    store.set_run_status(run_id, RunStatus.AWAITING_HUMAN, actor="chronos", stage="verify")
    store.set_run_status(run_id, RunStatus.RUNNING, actor="zeus", stage="verify")
    store.append_event(
        run_id=run_id,
        stage="orchestrate",
        event_type="post_dag.repair_turn_completed",
        actor="chronos",
        payload={"repair_round": 1, "completed": True, "stop_reason": "done"},
    )

    post_dag = build_run_projection(store, tmp_path, run_id)["post_dag"]
    assert post_dag is not None
    rounds = post_dag["rounds"]
    assert [row["sequence"] for row in rounds] == [1, 2, 3]
    assert [row["reported_round"] for row in rounds] == [1, 2, 1]
    assert len({row["event_seq"] for row in rounds}) == 3


def test_review_delivery_banner_surfaces_failed_product_verification(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "runs.db")
    run_id = _seed_approved_run(store)
    _append_product_verified(store, run_id, passed=False)

    projection = build_run_projection(store, tmp_path, run_id)
    banner = projection["hitl_banner"]
    assert banner is not None
    assert banner["kind"] == "review_delivery"
    assert banner["tone"] == "danger"
    assert banner["actions"] == ["retry_workflow"]
    assert "交付验收未通过" in banner["headline"]
    assert "boot.log 显示启动失败" in banner["detail"]
    assert projection["post_dag"]["status"] == "awaiting_human"


def test_review_delivery_banner_is_warn_when_delivery_is_clean(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "runs.db")
    run_id = _seed_approved_run(store)
    _append_product_verified(store, run_id, passed=True)

    banner = build_run_projection(store, tmp_path, run_id)["hitl_banner"]
    assert banner is not None
    assert banner["kind"] == "review_delivery"
    assert banner["tone"] == "warn"
    assert banner["actions"] == ["retry_workflow"]


def test_product_artifact_endpoint_serves_allowlisted_files_only(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "runs.db")
    run_id = _seed_approved_run(store)
    app = AriadneApp(store=store, workspace_root=tmp_path)
    verify_dir = tmp_path / ".olympus" / "runs" / run_id / "artifacts" / "verify_product"
    verify_dir.mkdir(parents=True)
    (verify_dir / "report.json").write_text('{"ok": true}', encoding="utf-8")
    (verify_dir / "boot.log").write_text("ready\n", encoding="utf-8")
    png = b"\x89PNG\r\n\x1a\nfake"
    (verify_dir / "home.png").write_bytes(png)

    with TestClient(create_fastapi_app(app)) as client:
        proj = client.get(f"/api/runs/{run_id}").json()["projection"]
        from hashlib import sha256

        _append_product_verified(
            store,
            run_id,
            passed=True,
            extra={
                "screenshot_path": str(verify_dir / "home.png"),
                "screenshot_sha256": sha256(png).hexdigest(),
            },
        )
        proj = client.get(f"/api/runs/{run_id}").json()["projection"]
        assert proj["delivery_acceptance"]["product_verification"]["has_screenshot"] is True

        report = client.get(f"/api/runs/{run_id}/product-artifact/report")
        assert report.status_code == 200
        assert report.headers["content-type"].startswith("application/json")
        assert report.headers["cache-control"] == "no-store"
        assert report.json() == {"ok": True}

        boot = client.get(f"/api/runs/{run_id}/product-artifact/boot_log")
        assert boot.status_code == 200
        assert boot.headers["content-type"].startswith("text/plain")
        assert boot.headers["cache-control"] == "no-store"
        assert boot.text == "ready\n"

        shot = client.get(f"/api/runs/{run_id}/product-artifact/screenshot")
        assert shot.status_code == 200
        assert shot.headers["content-type"] == "image/png"
        assert shot.headers["cache-control"] == "no-store"
        assert shot.content == png

        assert client.get(f"/api/runs/{run_id}/product-artifact/secrets").status_code == 400
        assert client.get("/api/runs/run-missing/product-artifact/report").status_code == 404

        (verify_dir / "boot.log").unlink()
        missing = client.get(f"/api/runs/{run_id}/product-artifact/boot_log")
        assert missing.status_code == 404
        assert missing.headers["cache-control"] == "no-store"

        outside = tmp_path / "outside.log"
        outside.write_text("secret\n", encoding="utf-8")
        (verify_dir / "boot.log").symlink_to(outside)
        symlinked = client.get(f"/api/runs/{run_id}/product-artifact/boot_log")
        assert symlinked.status_code == 404
        assert "secret" not in symlinked.text

        real_dir = verify_dir.with_name("verify_product_real")
        verify_dir.rename(real_dir)
        verify_dir.symlink_to(real_dir)
        assert client.get(f"/api/runs/{run_id}/product-artifact/report").status_code == 404

        # Symlinked run_dir itself must also be rejected against artifacts_root.
        run_root = tmp_path / ".olympus" / "runs" / run_id
        real_run = run_root.with_name(f"{run_id}-real")
        verify_dir.unlink()
        real_dir.rename(verify_dir)
        # FIFO at an artifact path must not block projection or download (404 immediately).
        import os

        if hasattr(os, "mkfifo"):
            (verify_dir / "boot.log").unlink(missing_ok=True)
            os.mkfifo(verify_dir / "boot.log")
            assert client.get(f"/api/runs/{run_id}/product-artifact/boot_log").status_code == 404
            proj_fifo = client.get(f"/api/runs/{run_id}").json()["projection"]
            assert proj_fifo["delivery_acceptance"]["product_verification"]["has_boot_log"] is False
            (verify_dir / "boot.log").unlink()

        run_root.rename(real_run)
        run_root.symlink_to(real_run)
        assert client.get(f"/api/runs/{run_id}/product-artifact/report").status_code == 404


def test_dag_node_review_deferred_and_escape_hatch_lifecycle(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "runs.db")
    run_id = _seed_approved_run(store, status=RunStatus.RUNNING)

    def node() -> dict[str, object]:
        return build_run_projection(store, tmp_path, run_id)["dag"]["nodes"][0]

    assert node()["review_deferred"] is False
    store.append_event(
        run_id=run_id, stage="verify", event_type="task.review_deferred", actor="chronos",
        payload={"task_id": "T01", "attempt": 1, "review_mode": "post_dag"},
    )
    projection = build_run_projection(store, tmp_path, run_id)
    assert projection["dag"]["nodes"][0]["review_deferred"] is True
    assert projection["recent_progress"]["event_type"] == "task.review_deferred"

    store.append_event(
        run_id=run_id, stage="verify", event_type="task.deferred_review_passed", actor="argus",
        payload={"task_id": "T01"},
    )
    assert node()["review_deferred"] is False

    store.append_event(
        run_id=run_id, stage="verify", event_type="task.review_deferred", actor="chronos",
        payload={"task_id": "T01", "attempt": 1, "review_mode": "post_dag"},
    )
    store.append_event(
        run_id=run_id, stage="orchestrate", event_type="task.leased", actor="scheduler",
        payload={"task_id": "T01", "attempt": 2, "lease_generation": 2},
    )
    assert node()["review_deferred"] is False

    violations = [
        {
            "file_path": "src/app.py",
            "line": index + 1,
            "rule": f"rule-{index}",
            "message": "x" * 300,
        }
        for index in range(12)
    ]
    store.append_event(
        run_id=run_id, stage="verify", event_type="task.escape_hatch_rejected", actor="chronos",
        payload={
            "task_id": "T01",
            "attempt": 2,
            "violations": [
                {"file_path": "src/app.py", "line": 1, "rule": "no-sleep", "message": "blocked"}
            ],
        },
    )
    store.append_event(
        run_id=run_id, stage="verify", event_type="task.escape_hatch_rejected", actor="chronos",
        payload={"task_id": "T01", "attempt": 2, "violations": violations},
    )
    flagged = node()
    assert flagged["escape_hatch_rejections"] == 2
    findings = flagged["escape_hatch_findings"]
    assert len(findings) == 10
    assert all(len(item) <= 240 for item in findings)
    assert all("rule-" in item for item in findings)

    store.append_event(
        run_id=run_id, stage="verify", event_type="task.escape_hatch_rejected", actor="chronos",
        payload={
            "task_id": "T01",
            "attempt": 2,
            "violations": [
                {"file_path": "src/app.py", "line": 9, "rule": "no-sleep", "message": "latest"}
            ],
        },
    )
    reflagged = node()
    assert reflagged["escape_hatch_rejections"] == 3
    assert reflagged["escape_hatch_findings"] == ["src/app.py:9 no-sleep: latest"]


def test_waterfall_is_honest_without_recorded_receipts(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "runs.db")
    run_id = _seed_approved_run(store, status=RunStatus.RUNNING)

    projection = build_run_projection(store, tmp_path, run_id)
    turns = projection["waterfall_turns"]
    assert turns
    assert all(turn["duration_ms"] == 0 for turn in turns)
    assert all(turn["receipt"] is None for turn in turns)
    serialized = json.dumps(turns, ensure_ascii=False)
    for fake in ("18420", "9360", "12680"):
        assert fake not in serialized
    assert "指出最早候补者已取消边界并给出事务归因" not in serialized
    offsets = [turn["offset_pct"] for turn in turns]
    assert offsets == sorted(offsets)


def test_malformed_events_and_receipts_never_500_projection(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "runs.db")
    run_id = _seed_approved_run(store, status=RunStatus.RUNNING)
    store.append_event(
        run_id=run_id,
        stage="verify",
        event_type="product.verified",
        actor="chronos",
        payload={"passed": True, "node": [], "summary": "ok"},
    )
    store.append_event(
        run_id=run_id,
        stage="verify",
        event_type="post_dag.repro_rechecked",
        actor="chronos",
        payload={"repair_round": 1, "to": 1, "still_failing_count": False},
    )
    store.append_event(
        run_id=run_id,
        stage="verify",
        event_type="task.review_deferred",
        actor="chronos",
        payload={"task_id": []},
    )
    store.append_event(
        run_id=run_id,
        stage="orchestrate",
        event_type="turn.receipt",
        actor="hephaestus:T01",
        payload={"task_id": "T01", "broken": True},
    )

    projection = build_run_projection(store, tmp_path, run_id)
    RunProjection.model_validate(projection)
    recheck = next(r for r in projection["post_dag"]["rounds"] if r["phase"] == "recheck")
    assert recheck["outcome"] == "failed"


def test_post_dag_status_waterfall_and_review_delivery_failure_priority(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "runs.db")
    run_id = _seed_approved_run(store, status=RunStatus.RUNNING)
    _append_product_verified(store, run_id, passed=True)
    # While RUNNING before Argus finishes, post_dag must not report passed prematurely.
    running_proj = build_run_projection(store, tmp_path, run_id)
    assert running_proj["post_dag"]["status"] == "verifying"

    store.set_run_status(run_id, RunStatus.PAUSED, actor="zeus", stage="verify")
    assert build_run_projection(store, tmp_path, run_id)["post_dag"]["status"] == "paused"

    store.set_run_status(run_id, RunStatus.FAILED, actor="chronos", stage="verify")
    assert build_run_projection(store, tmp_path, run_id)["post_dag"]["status"] == "failed"

    # Repro failure while RUNNING makes Argus waterfall turn blocked, never accepted.
    store.set_run_status(run_id, RunStatus.RUNNING, actor="zeus", stage="verify")
    store.append_event(
        run_id=run_id,
        stage="verify",
        event_type="post_dag.repro_rechecked",
        actor="chronos",
        payload={"repair_round": 1, "checked_count": 1, "still_failing_count": 1},
    )
    repro_proj = build_run_projection(store, tmp_path, run_id)
    argus_turn = next(t for t in repro_proj["waterfall_turns"] if t["actor"] == "Argus")
    assert argus_turn["status"] == "blocked"

    # When paused after a failed round, both post_dag and Argus waterfall report paused.
    store.set_run_status(run_id, RunStatus.PAUSED, actor="zeus", stage="verify")
    paused_proj = build_run_projection(store, tmp_path, run_id)
    assert paused_proj["post_dag"]["status"] == "paused"
    paused_argus = next(t for t in paused_proj["waterfall_turns"] if t["actor"] == "Argus")
    assert paused_argus["status"] == "paused"

    # Non-HTTP COMPLETED run with failed product verification reports failed, never verifying.
    store.set_run_status(run_id, RunStatus.COMPLETED, actor="chronos", stage="verify")
    completed_fail = build_run_projection(store, tmp_path, run_id)
    assert completed_fail["post_dag"]["status"] == "failed"
    completed_argus = next(t for t in completed_fail["waterfall_turns"] if t["actor"] == "Argus")
    assert completed_argus["status"] == "blocked"

    # Argus invalid output transitions to AWAITING_HUMAN with concrete failure detail.
    store.set_run_status(
        run_id,
        RunStatus.AWAITING_HUMAN,
        actor="chronos",
        stage="verify",
        detail={"reason": "review_output_invalid", "failure": "Argus JSON parse failed"},
    )
    awaiting_proj = build_run_projection(store, tmp_path, run_id)
    banner = awaiting_proj["hitl_banner"]
    assert banner is not None
    assert banner["kind"] == "review_delivery"
    assert banner["tone"] == "danger"
    assert banner["detail"].startswith("Argus JSON parse failed")


def test_waterfall_uses_latest_worker_receipt_and_clears_stale_review_deferred(
    tmp_path: Path,
) -> None:
    from olympus.harness.receipt import build_turn_receipt

    store = RunStore(tmp_path / "runs.db")
    run_id = _seed_approved_run(store, status=RunStatus.RUNNING, task_status=TaskStatus.READY)
    store.append_event(
        run_id=run_id,
        stage="verify",
        event_type="task.review_deferred",
        actor="chronos",
        payload={"task_id": "T01", "attempt": 1},
    )
    first = build_turn_receipt(
        turn_id="turn-t01-a1",
        actor="hephaestus:T01",
        task_id="T01",
        events=[{"kind": "tool_end", "tool": "run_bash", "is_error": True, "duration_ms": 100}],
    )
    second = build_turn_receipt(
        turn_id="turn-t01-a2",
        actor="hephaestus:T01",
        task_id="T01",
        events=[{"kind": "tool_end", "tool": "run_bash", "is_error": False, "duration_ms": 900}],
    )
    store.append_event(
        run_id=run_id, stage="orchestrate", event_type="turn.receipt", actor="hephaestus:T01",
        payload=first,
    )
    store.append_event(
        run_id=run_id, stage="orchestrate", event_type="turn.receipt", actor="hephaestus:T01",
        payload=second,
    )
    proj = build_run_projection(store, tmp_path, run_id)
    assert proj["dag"]["nodes"][0]["review_deferred"] is False
    t01_turn = next(t for t in proj["waterfall_turns"] if t["task_id"] == "T01")
    assert t01_turn["turn_id"] == "turn-t01-a2"
    assert t01_turn["duration_ms"] == 900


def test_product_verification_hides_stale_screenshot_when_latest_round_skips_it(
    tmp_path: Path,
) -> None:
    from hashlib import sha256

    store = RunStore(tmp_path / "runs.db")
    run_id = _seed_approved_run(store, status=RunStatus.COMPLETED)
    art_dir = tmp_path / ".olympus" / "runs" / run_id / "artifacts" / "verify_product"
    art_dir.mkdir(parents=True, exist_ok=True)
    png_old = b"\x89PNG\r\n\x1a\nold"
    (art_dir / "home.png").write_bytes(png_old)

    store.append_event(
        run_id=run_id,
        stage="verify",
        event_type="product.verified",
        actor="verify_product",
        payload={
            "passed": False,
            "summary": "Round 1 failed",
            "screenshot_path": str(art_dir / "home.png"),
            "screenshot_sha256": sha256(png_old).hexdigest(),
            "checks": [{"name": "screenshot", "status": "passed", "detail": "ok"}],
        },
    )
    first = build_run_projection(store, tmp_path, run_id)
    assert first["delivery_acceptance"]["product_verification"]["has_screenshot"] is True

    store.append_event(
        run_id=run_id,
        stage="verify",
        event_type="product.verified",
        actor="verify_product",
        payload={
            "passed": True,
            "summary": "Round 2 passed without screenshot",
            "screenshot_path": None,
            "checks": [
                {"name": "http_boot", "status": "skipped_non_http", "detail": "cli"},
                {"name": "screenshot", "status": "skipped", "detail": "none"},
            ],
        },
    )
    second = build_run_projection(store, tmp_path, run_id)
    assert second["delivery_acceptance"]["product_verification"]["has_screenshot"] is False


def test_product_screenshot_endpoint_binds_to_event_seq_and_sha256(tmp_path: Path) -> None:
    from hashlib import sha256

    store = RunStore(tmp_path / "runs.db")
    run_id = _seed_approved_run(store, status=RunStatus.AWAITING_HUMAN)
    app = AriadneApp(store=store, workspace_root=tmp_path)
    art_dir = tmp_path / ".olympus" / "runs" / run_id / "artifacts" / "verify_product"
    art_dir.mkdir(parents=True, exist_ok=True)
    png1 = b"\x89PNG\r\n\x1a\nround1"
    png2 = b"\x89PNG\r\n\x1a\nround2"
    (art_dir / "home.png").write_bytes(png1)

    # Legacy/unhashed product.verified without screenshot_sha256 fails closed.
    _append_product_verified(
        store, run_id, passed=False, extra={"screenshot_path": str(art_dir / "home.png")}
    )
    with TestClient(create_fastapi_app(app)) as client:
        unhashed = client.get(f"/api/runs/{run_id}").json()["projection"]["delivery_acceptance"][
            "product_verification"
        ]
        assert unhashed["has_screenshot"] is False
        assert unhashed["screenshot_sha256"] is None
        assert (
            client.get(
                f"/api/runs/{run_id}/product-artifact/screenshot?v={unhashed['event_seq']}"
            ).status_code
            == 404
        )

        # Hashed product.verified binds to exact round-1 bytes.
        _append_product_verified(
            store,
            run_id,
            passed=False,
            extra={
                "screenshot_path": str(art_dir / "home.png"),
                "screenshot_sha256": sha256(png1).hexdigest(),
            },
        )
        pv1 = client.get(f"/api/runs/{run_id}").json()["projection"]["delivery_acceptance"][
            "product_verification"
        ]
        seq1 = pv1["event_seq"]
        sha1 = pv1["screenshot_sha256"]
        assert pv1["has_screenshot"] is True
        assert sha1 == sha256(png1).hexdigest()

        ok1 = client.get(f"/api/runs/{run_id}/product-artifact/screenshot?v={seq1}&sha={sha1}")
        assert ok1.status_code == 200
        assert ok1.content == png1

        # Overwriting home.png before round-2 event hides screenshot on refresh & returns 404.
        (art_dir / "home.png").write_bytes(png2)
        refreshed_mid = client.get(f"/api/runs/{run_id}").json()["projection"][
            "delivery_acceptance"
        ]["product_verification"]
        assert refreshed_mid["event_seq"] == seq1
        assert refreshed_mid["has_screenshot"] is False
        assert refreshed_mid["screenshot_sha256"] is None
        stale_mid = client.get(
            f"/api/runs/{run_id}/product-artifact/screenshot?v={seq1}&sha={sha1}"
        )
        assert stale_mid.status_code == 404

        # Publishing round-2 event with png2 sha restores screenshot for seq2 only.
        _append_product_verified(
            store,
            run_id,
            passed=True,
            extra={
                "screenshot_path": str(art_dir / "home.png"),
                "screenshot_sha256": sha256(png2).hexdigest(),
            },
        )
        pv2 = client.get(f"/api/runs/{run_id}").json()["projection"]["delivery_acceptance"][
            "product_verification"
        ]
        seq2 = pv2["event_seq"]
        sha2 = pv2["screenshot_sha256"]
        assert seq2 > seq1
        assert pv2["has_screenshot"] is True
        assert sha2 == sha256(png2).hexdigest()
        stale_after = client.get(f"/api/runs/{run_id}/product-artifact/screenshot?v={seq1}")
        assert stale_after.status_code == 404
        ok2 = client.get(f"/api/runs/{run_id}/product-artifact/screenshot?v={seq2}&sha={sha2}")
        assert ok2.status_code == 200
        assert ok2.content == png2


def test_product_evidence_hashes_are_rechecked_on_read(tmp_path: Path) -> None:
    from hashlib import sha256

    store = RunStore(tmp_path / "runs.db")
    rid = _seed_approved_run(store)
    app = AriadneApp(store=store, workspace_root=tmp_path)
    verify_dir = app.artifacts_root / rid / "artifacts" / "verify_product"
    verify_dir.mkdir(parents=True)
    files = {"report": "report.json", "boot_log": "boot.log", "screenshot": "home.png"}
    for filename in files.values():
        (verify_dir / filename).write_bytes(b"original")
    digest = sha256(b"original").hexdigest()
    _append_product_verified(
        store, rid, passed=True,
        extra={
            "evidence_hashes": {"report": digest, "boot_log": digest},
            "screenshot_path": "home.png", "screenshot_sha256": digest,
        },
    )
    with TestClient(create_fastapi_app(app)) as client:
        base = f"/api/runs/{rid}"
        for kind, name in files.items():
            target = base + "/product-artifact/" + kind
            assert client.get(target).content == b"original"
            (verify_dir / name).write_bytes(b"changed")
            assert client.get(target).status_code == 404
            view = client.get(base).json()["projection"]["delivery_acceptance"]
            product = view["product_verification"]
            assert not product["passed"]
            assert not product[f"has_{kind}"]
            assert product["checks"][-1]["status"] == "unverified"
            assert product["checks"][-1]["name"] == f"artifact_integrity:{kind}"
            (verify_dir / name).write_bytes(b"original")


def test_board_payload_preserves_active_agent_runs_when_human_runs_exceed_limit(
    tmp_path: Path,
) -> None:
    from olympus.web.projection import build_board_payload

    store = RunStore(tmp_path / "runs.db")
    human_ids: list[str] = []
    for idx in range(4):
        rid = store.create_run(title=f"human-{idx}", workflow_name="product_blueprint")
        store.set_run_status(rid, RunStatus.AWAITING_HUMAN, actor="test", stage="align")
        human_ids.append(rid)

    done_ids: list[str] = []
    for idx in range(2):
        rid = store.create_run(title=f"done-{idx}", workflow_name="product_blueprint")
        store.set_run_status(rid, RunStatus.COMPLETED, actor="test", stage="graph")
        done_ids.append(rid)

    agent_id = store.create_run(title="active-agent-run", workflow_name="product_blueprint")
    store.set_run_status(agent_id, RunStatus.ALIGNING, actor="test", stage="align")

    # limit=3 is smaller than len(human_ids)=4; both human and active agent runs must survive
    # in recency order (newest active agent run appears first), while done runs are truncated to 0.
    payload = build_board_payload(store, limit=3)
    returned_ids = [item["run_id"] for item in payload["runs"]]
    assert returned_ids[0] == agent_id
    assert set(human_ids).issubset(returned_ids)
    assert all(did not in returned_ids for did in done_ids)

    # When cap has spare room beyond active (human + agent), done runs fill remaining slots.
    expanded = build_board_payload(store, limit=6)
    expanded_ids = [item["run_id"] for item in expanded["runs"]]
    assert set(human_ids).issubset(expanded_ids)
    assert agent_id in expanded_ids
    assert sum(1 for did in done_ids if did in expanded_ids) == 1


def test_delivery_output_projects_overlay_dir_and_verified_launch_command(
    tmp_path: Path,
) -> None:
    import shlex

    store = RunStore(tmp_path / "runs.db")
    run_id = _seed_approved_run(store, status=RunStatus.COMPLETED)
    run_dir = tmp_path / ".olympus" / "runs" / run_id
    overlay = run_dir / "accepted_overlay"
    (overlay / "server").mkdir(parents=True)
    (overlay / "web").mkdir(parents=True)
    (overlay / "node_modules" / "pkg").mkdir(parents=True)
    (overlay / "package.json").write_text('{"name":"demo"}', encoding="utf-8")
    (overlay / "server" / "main.ts").write_text("console.log('hi')\n", encoding="utf-8")
    (overlay / "web" / "index.html").write_text("<h1>demo</h1>", encoding="utf-8")
    (overlay / "node_modules" / "pkg" / "index.js").write_text("", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (overlay / "escape.txt").symlink_to(outside)

    _append_product_verified(
        store,
        run_id,
        passed=True,
        extra={
            "checks": [
                {"name": "discovery", "status": "passed", "detail": "npm start"},
                {"name": "boot-1", "status": "passed", "detail": "ok", "port": 3000},
            ]
        },
    )

    projection = build_run_projection(store, tmp_path, run_id)
    RunProjection.model_validate(projection)

    output = projection["delivery_acceptance"]["output"]
    assert output is not None
    expected_dir = str(overlay.resolve())
    assert output["output_dir"] == expected_dir
    assert output["workspace_root"] == str(tmp_path.resolve())
    assert output["same_as_workspace"] is False
    assert output["file_count"] == 3
    assert output["top_level_entries"] == ["package.json", "server/", "web/"]
    assert output["entrypoint"] == "npm start"
    assert output["launch_command"] == f"cd {shlex.quote(expected_dir)} && npm start"

    # Also verify report.json fallback when product.verified omits the discovery check.
    verify_dir = run_dir / "artifacts" / "verify_product"
    verify_dir.mkdir(parents=True)
    report_bytes = json.dumps(
        {
            "passed": True,
            "deliverable_kind": "web_app",
            "entrypoint": "node --experimental-strip-types server/main.ts",
        }
    ).encode("utf-8")
    (verify_dir / "report.json").write_bytes(report_bytes)
    _append_product_verified(
        store,
        run_id,
        passed=True,
        extra={
            "checks": [{"name": "boot-1", "status": "passed", "detail": "ok", "port": 3001}],
        },
    )
    fallback_proj = build_run_projection(store, tmp_path, run_id)
    RunProjection.model_validate(fallback_proj)
    fallback_out = fallback_proj["delivery_acceptance"]["output"]
    assert fallback_out["entrypoint"] == "node --experimental-strip-types server/main.ts"
    assert fallback_out["deliverable_kind"] == "web_app"
    assert fallback_out["launch_command"] == (
        f"cd {shlex.quote(expected_dir)} && node --experimental-strip-types server/main.ts"
    )


def test_delivery_output_rejects_symlink_overlay_and_unsafe_entrypoint(
    tmp_path: Path,
) -> None:
    from hashlib import sha256

    store = RunStore(tmp_path / "runs.db")
    run_id = _seed_approved_run(store, status=RunStatus.COMPLETED)
    run_dir = tmp_path / ".olympus" / "runs" / run_id
    run_dir.mkdir(parents=True)
    external_dir = tmp_path / "external_secret_dir"
    external_dir.mkdir()
    (external_dir / "secret.txt").write_text("top-secret", encoding="utf-8")
    (run_dir / "accepted_overlay").symlink_to(external_dir)

    proj_sym = build_run_projection(store, tmp_path, run_id)
    RunProjection.model_validate(proj_sym)
    assert proj_sym["delivery_acceptance"]["output"] is None

    # Replace symlink with real overlay, then reject multiline discovery and tampered report.json.
    (run_dir / "accepted_overlay").unlink()
    real_overlay = run_dir / "accepted_overlay"
    real_overlay.mkdir()
    (real_overlay / "app.py").write_text("print('ok')\n", encoding="utf-8")
    verify_dir = run_dir / "artifacts" / "verify_product"
    verify_dir.mkdir(parents=True)
    (verify_dir / "report.json").write_text(
        json.dumps({"entrypoint": "python3 app.py", "deliverable_kind": "web_app"}),
        encoding="utf-8",
    )
    _append_product_verified(
        store,
        run_id,
        passed=True,
        extra={
            "checks": [
                {"name": "discovery", "status": "passed", "detail": "npm start\nrm -rf /"},
            ],
            "evidence_hashes": {"report": sha256(b"different-report").hexdigest()},
        },
    )
    proj_unsafe = build_run_projection(store, tmp_path, run_id)
    RunProjection.model_validate(proj_unsafe)
    output = proj_unsafe["delivery_acceptance"]["output"]
    assert output is not None
    assert output["output_dir"] == str(real_overlay.resolve())
    assert output["entrypoint"] is None
    assert output["launch_command"] is None


def test_delivery_output_without_product_verification_omits_launch_command(
    tmp_path: Path,
) -> None:
    store = RunStore(tmp_path / "runs.db")
    run_id = _seed_approved_run(store, status=RunStatus.COMPLETED)
    overlay = tmp_path / ".olympus" / "runs" / run_id / "accepted_overlay"
    overlay.mkdir(parents=True)
    (overlay / "README.md").write_text("# lib\n", encoding="utf-8")

    projection = build_run_projection(store, tmp_path, run_id)
    RunProjection.model_validate(projection)
    output = projection["delivery_acceptance"]["output"]
    assert output is not None
    assert output["output_dir"] == str(overlay.resolve())
    assert output["file_count"] == 1
    assert output["top_level_entries"] == ["README.md"]
    assert output["entrypoint"] is None
    assert output["launch_command"] is None


def test_delivery_output_wsl_windows_translation_and_quote_guard(tmp_path: Path) -> None:
    from olympus.web.acceptance import (
        _build_wsl_windows_launch_command,
        _wsl_path_to_windows,
        build_delivery_output,
    )

    assert (
        _wsl_path_to_windows("/mnt/c/Users/demo/project/accepted_overlay")
        == r"C:\Users\demo\project\accepted_overlay"
    )
    assert _wsl_path_to_windows("/mnt/d") == "D:\\"
    assert _wsl_path_to_windows("/home/dev/project") is None

    assert (
        _build_wsl_windows_launch_command("/mnt/c/demo/app", "bash run.sh")
        == 'wsl -e bash -lc "cd \'/mnt/c/demo/app\' && bash run.sh"'
    )
    for unsafe in ('bad"quote', "bad$var", "bad`tick`", "bad%TEMP%", "bad'quote", r"bad\slash"):
        assert _build_wsl_windows_launch_command(f"/mnt/c/{unsafe}", "npm start") is None
        assert _build_wsl_windows_launch_command("/mnt/c/ok", unsafe) is None

    run_dir = tmp_path / "run-wsl-test"
    overlay = run_dir / "accepted_overlay"
    overlay.mkdir(parents=True)
    (overlay / "run.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    product = {
        "passed": True,
        "checks": [{"name": "discovery", "status": "passed", "detail": "bash run.sh"}],
        "has_report": False,
    }

    wsl_out = build_delivery_output(
        None,
        run_dir,
        product=product,
        workspace_root=tmp_path,
        artifacts_root=tmp_path,
        is_wsl=True,
    )
    assert wsl_out is not None
    expected_dir = str(overlay.resolve())
    assert wsl_out["windows_launch_command"] == (
        f'wsl -e bash -lc "cd \'{expected_dir}\' && bash run.sh"'
    )

    linux_out = build_delivery_output(
        None,
        run_dir,
        product=product,
        workspace_root=tmp_path,
        artifacts_root=tmp_path,
        is_wsl=False,
    )
    assert linux_out is not None
    assert linux_out["windows_output_dir"] is None
    assert linux_out["windows_launch_command"] is None


def test_pstack_hillclimb_blocked_pause_projects_reason_and_failure_summary(
    tmp_path: Path,
) -> None:
    """Issue #578: non-clarification hillclimb pause projects active_pause, banner, and counts."""
    store = RunStore(tmp_path / "runs.db")
    run_id = store.create_run(
        run_id="run-hillclimb-freeze",
        title="Optimize matrix kernel",
        workflow_name="pstack_hillclimb",
    )
    reason = (
        "Failed to freeze harness before iteration 1: "
        "Frozen harness path 'scripts/eval_metric.py' does not exist"
    )
    store.append_event(
        run_id=run_id,
        stage="graph",
        event_type="graph.node_started",
        actor="workflow_engine",
        payload={"node": "hillclimb", "kind": "hillclimb_loop"},
    )
    store.append_event(
        run_id=run_id,
        stage="graph",
        event_type="graph.node_paused",
        actor="workflow_engine",
        payload={"node": "hillclimb", "reason": reason},
    )
    paused_ev = store.append_event(
        run_id=run_id,
        stage="graph",
        event_type="graph.paused",
        actor="workflow_engine",
        payload={"node": "hillclimb", "reason": reason},
    )
    store.set_run_status(
        run_id,
        RunStatus.AWAITING_HUMAN,
        actor="supervisor",
        stage="graph",
        detail={"paused_node": "hillclimb", "pause_reason": reason},
    )

    projection = build_run_projection(store, tmp_path, run_id)
    RunProjection.model_validate(projection)

    active_pause = projection["active_pause"]
    assert active_pause is not None
    assert active_pause["node"] == "hillclimb"
    assert active_pause["pause_kind"] == "blocked"
    assert active_pause["reason"] == reason
    assert active_pause["event_seq"] == paused_ev.event_seq
    assert active_pause["event_type"] == "graph.paused"
    assert active_pause["stage"]

    assert projection["workflow"]["paused"]["node"] == "hillclimb"
    assert projection["workflow"]["paused"]["pause_kind"] == "blocked"
    assert projection["workflow"]["paused"]["reason"] == reason
    assert projection["workflow"]["paused"]["event_seq"] == paused_ev.event_seq
    assert projection["unresolved_blockers"] == []

    banner = projection["hitl_banner"]
    assert banner is not None
    assert banner["kind"] == "stage_paused"
    assert banner["tone"] == "warn"
    assert banner["detail"] == reason
    assert banner["actions"] == ["retry_workflow"]

    summary = projection["failure_summary"]
    assert summary["failure_count"] == 1
    assert summary["human_intervention_count"] == 1
    assert summary["active_pause_blocked"] is True


def test_pstack_craft_node_paused_only_and_clarify_pause_classification(
    tmp_path: Path,
) -> None:
    """Issue #578: graph.node_paused-only blocked pause vs explicit clarify pause stay distinct."""
    store = RunStore(tmp_path / "runs.db")

    # 1. Blocked pause emitted via graph.node_paused only (no graph.paused) + secret redaction.
    blocked_id = store.create_run(
        run_id="run-craft-node-paused",
        title="Fix parser edge case",
        workflow_name="pstack_craft",
    )
    node_ev = store.append_event(
        run_id=blocked_id,
        stage="craft",
        event_type="graph.node_paused",
        actor="workflow_engine",
        payload={
            "node": "build",
            "pause_kind": "blocked",
            "reason": "Build harness rejected diff with token sk-secret-1234567890abcdef",
        },
    )
    store.set_run_status(blocked_id, RunStatus.AWAITING_HUMAN, actor="supervisor", stage="graph")

    blocked_proj = build_run_projection(store, tmp_path, blocked_id)
    RunProjection.model_validate(blocked_proj)
    assert blocked_proj["active_pause"] is not None
    assert blocked_proj["active_pause"]["node"] == "build"
    assert blocked_proj["active_pause"]["stage"] == "craft"
    assert blocked_proj["active_pause"]["pause_kind"] == "blocked"
    assert blocked_proj["active_pause"]["event_seq"] == node_ev.event_seq
    assert "sk-secret-1234567890abcdef" not in (blocked_proj["active_pause"]["reason"] or "")
    assert blocked_proj["workflow"]["paused"]["node"] == "build"
    assert blocked_proj["workflow"]["node_statuses"]["build"] == "paused"
    assert blocked_proj["hitl_banner"]["kind"] == "stage_paused"
    assert blocked_proj["failure_summary"] == {
        "failure_count": 1,
        "human_intervention_count": 1,
        "active_pause_blocked": True,
    }

    # 2. Genuine pstack_craft clarification pause keeps pause_kind='clarify' and 0 failures.
    clarify_id = store.create_run(
        run_id="run-craft-clarify",
        title="Support number formats",
        workflow_name="pstack_craft",
    )
    store.append_event(
        run_id=clarify_id,
        stage="craft",
        event_type="craft.evidence_recorded",
        actor="prometheus",
        payload={"unresolved_questions": ["Should decimals be supported?"]},
    )
    store.append_event(
        run_id=clarify_id,
        stage="graph",
        event_type="graph.paused",
        actor="workflow_engine",
        payload={"node": "explore", "reason": "Should decimals be supported?"},
    )
    store.set_run_status(clarify_id, RunStatus.AWAITING_HUMAN, actor="supervisor", stage="graph")

    clarify_proj = build_run_projection(store, tmp_path, clarify_id)
    RunProjection.model_validate(clarify_proj)
    assert clarify_proj["active_pause"] is not None
    assert clarify_proj["active_pause"]["pause_kind"] == "clarify"
    assert clarify_proj["hitl_banner"] is None
    assert clarify_proj["failure_summary"] == {
        "failure_count": 0,
        "human_intervention_count": 1,
        "active_pause_blocked": False,
    }

    # 3. run.paused with an error payload surfaces detail in run_paused banner & active_pause.
    err_paused_id = store.create_run(
        run_id="run-error-paused",
        title="Arena candidate timeout",
        workflow_name="pstack_arena",
    )
    store.append_event(
        run_id=err_paused_id,
        stage="arena",
        event_type="run.paused",
        actor="arena",
        payload={"node": "arena_race", "error": "Sandbox worktree creation failed"},
    )
    store.set_run_status(err_paused_id, RunStatus.PAUSED, actor="supervisor", stage="arena")

    err_paused_proj = build_run_projection(store, tmp_path, err_paused_id)
    RunProjection.model_validate(err_paused_proj)
    assert err_paused_proj["active_pause"]["pause_kind"] == "blocked"
    assert err_paused_proj["active_pause"]["reason"] == "Sandbox worktree creation failed"
    assert err_paused_proj["hitl_banner"]["kind"] == "run_paused"
    assert err_paused_proj["hitl_banner"]["tone"] == "warn"
    assert err_paused_proj["hitl_banner"]["detail"] == "Sandbox worktree creation failed"
    assert err_paused_proj["failure_summary"]["active_pause_blocked"] is True


def test_resumed_pause_clears_stale_workflow_paused_and_blocks_cross_boundary_leak(
    tmp_path: Path,
) -> None:
    """PR #580 P1 #1: resume clears workflow.paused + secret; later manual pause stays clean."""
    store = RunStore(tmp_path / "runs.db")
    run_id = store.create_run(
        run_id="run-hillclimb-resume-boundary",
        title="Hillclimb resume boundary",
        workflow_name="pstack_hillclimb",
    )
    leaked_secret = "sk-secret-hillclimb-9876543210abcdef"
    reason = f"Eval harness failed with key {leaked_secret}"
    store.append_event(
        run_id=run_id,
        stage="graph",
        event_type="graph.node_started",
        actor="workflow_engine",
        payload={"node": "hillclimb", "kind": "hillclimb_loop"},
    )
    store.append_event(
        run_id=run_id,
        stage="graph",
        event_type="graph.node_paused",
        actor="workflow_engine",
        payload={"node": "hillclimb", "reason": reason, "pause_kind": "blocked"},
    )
    store.append_event(
        run_id=run_id,
        stage="graph",
        event_type="graph.paused",
        actor="workflow_engine",
        payload={"node": "hillclimb", "reason": reason, "pause_kind": "blocked"},
    )
    store.set_run_status(
        run_id,
        RunStatus.AWAITING_HUMAN,
        actor="supervisor",
        stage="graph",
        detail={"paused_node": "hillclimb", "pause_reason": reason, "pause_kind": "blocked"},
    )

    # 1. Resuming to RUNNING clears workflow.paused, stale paused node status, and any secret.
    store.append_event(
        run_id=run_id,
        stage="web",
        event_type="run.resumed",
        actor="human:operator",
        payload={"status": "running"},
    )
    store.set_run_status(run_id, RunStatus.RUNNING, actor="human:operator", stage="web")

    resumed_proj = build_run_projection(store, tmp_path, run_id)
    RunProjection.model_validate(resumed_proj)
    assert resumed_proj["active_pause"] is None
    assert resumed_proj["workflow"]["paused"] is None
    assert resumed_proj["workflow"]["node_statuses"]["hillclimb"] != "paused"
    assert all(n["status"] != "paused" for n in resumed_proj["workflow"]["nodes"])
    assert leaked_secret not in str(resumed_proj["workflow"])

    # 2. A subsequent plain manual run.paused must NOT resurrect pre-resume hillclimb error.
    store.append_event(
        run_id=run_id,
        stage="web",
        event_type="run.paused",
        actor="human:operator",
        payload={"status": "paused"},
    )
    store.set_run_status(run_id, RunStatus.PAUSED, actor="human:operator", stage="web")

    manual_proj = build_run_projection(store, tmp_path, run_id)
    RunProjection.model_validate(manual_proj)
    assert manual_proj["active_pause"] is not None
    assert manual_proj["active_pause"]["pause_kind"] == "manual_pause"
    assert manual_proj["active_pause"]["node"] is None
    assert manual_proj["active_pause"]["reason"] is None
    assert manual_proj["workflow"]["paused"] is None
    assert manual_proj["workflow"]["node_statuses"]["hillclimb"] != "paused"
    assert manual_proj["hitl_banner"]["kind"] == "run_paused"
    assert manual_proj["hitl_banner"]["tone"] == "info"
    assert manual_proj["failure_summary"]["active_pause_blocked"] is False
    assert leaked_secret not in str(manual_proj["workflow"])
    assert leaked_secret not in str(manual_proj["active_pause"])
    assert leaked_secret not in str(manual_proj["hitl_banner"])


def test_pause_kind_deliberate_design_clarify_dedup_and_post_plan_banner_precedence(
    tmp_path: Path,
) -> None:
    """PR #580 P1 #2: explicit pause_kind, clarify pair dedup, and post-plan stage_paused."""
    store = RunStore(tmp_path / "runs.db")

    # 1. deliberate_design with explicit pause_kind='blocked' classifies as blocked, not direction.
    delib_id = store.create_run(
        run_id="run-delib-blocked",
        title="Deliberation blocked",
        workflow_name="full_sdlc_tdd",
    )
    store.append_event(
        run_id=delib_id,
        stage="graph",
        event_type="graph.node_paused",
        actor="workflow_engine",
        payload={
            "node": "deliberate_design",
            "reason": "Deliberation provider failed with HTTP 503",
            "pause_kind": "blocked",
        },
    )
    store.append_event(
        run_id=delib_id,
        stage="graph",
        event_type="graph.paused",
        actor="workflow_engine",
        payload={
            "node": "deliberate_design",
            "reason": "Deliberation provider failed with HTTP 503",
            "pause_kind": "blocked",
        },
    )
    store.set_run_status(
        delib_id,
        RunStatus.AWAITING_HUMAN,
        actor="supervisor",
        stage="graph",
        detail={
            "paused_node": "deliberate_design",
            "pause_reason": "Deliberation provider failed with HTTP 503",
            "pause_kind": "blocked",
        },
    )

    delib_proj = build_run_projection(store, tmp_path, delib_id)
    RunProjection.model_validate(delib_proj)
    assert delib_proj["active_pause"] is not None
    assert delib_proj["active_pause"]["pause_kind"] == "blocked"
    assert delib_proj["hitl_banner"] is not None
    assert delib_proj["hitl_banner"]["kind"] == "stage_paused"
    assert delib_proj["failure_summary"] == {
        "failure_count": 1,
        "human_intervention_count": 1,
        "active_pause_blocked": True,
    }

    # 2. explore clarify pause emitting both graph.node_paused + graph.paused counts as 1, not 2.
    clarify_pair_id = store.create_run(
        run_id="run-craft-clarify-pair",
        title="Clarify pair dedup",
        workflow_name="pstack_craft",
    )
    store.append_event(
        run_id=clarify_pair_id,
        stage="craft",
        event_type="craft.evidence_recorded",
        actor="prometheus",
        payload={"unresolved_questions": ["Should empty input return 0?"]},
    )
    store.append_event(
        run_id=clarify_pair_id,
        stage="graph",
        event_type="graph.node_paused",
        actor="workflow_engine",
        payload={
            "node": "explore",
            "reason": "Should empty input return 0?",
            "pause_kind": "clarify",
        },
    )
    store.append_event(
        run_id=clarify_pair_id,
        stage="graph",
        event_type="graph.paused",
        actor="workflow_engine",
        payload={
            "node": "explore",
            "reason": "Should empty input return 0?",
            "pause_kind": "clarify",
        },
    )
    store.set_run_status(
        clarify_pair_id, RunStatus.AWAITING_HUMAN, actor="supervisor", stage="graph"
    )
    clarify_pair_proj = build_run_projection(store, tmp_path, clarify_pair_id)
    RunProjection.model_validate(clarify_pair_proj)
    assert clarify_pair_proj["failure_summary"] == {
        "failure_count": 0,
        "human_intervention_count": 1,
        "active_pause_blocked": False,
    }

    # 3. plan_approved=True + execute blocked pause surfaces stage_paused (not swallowed by elif).
    exec_id = store.create_run(
        run_id="run-post-plan-blocked",
        title="Post-plan execute blocked",
        workflow_name="full_sdlc_tdd",
    )
    spec = GoalSpec(
        spec_id="spec-post-plan",
        goal="Implement feature X",
        requirements=[
            RequirementItem(
                id="R1",
                description="Feature X works",
                acceptance_criteria=["pytest passes"],
            )
        ],
    )
    store.save_spec(exec_id, spec)
    store.record_approval(
        ApprovalRecord(
            run_id=exec_id,
            target=ApprovalTarget.GOAL_SPEC,
            target_id=spec.spec_id,
            target_hash=spec.content_hash,
            approver="human",
            decision=ApprovalDecision.APPROVED,
        )
    )
    plan = TaskPlan(
        plan_id="plan-post-plan",
        spec_id=spec.spec_id,
        spec_hash=spec.content_hash,
        tasks=[
            TaskNode(
                task_id="T1",
                title="Implement X",
                objective="Write X",
                requirement_refs=["R1"],
                write_scope=["src/x.py"],
                acceptance_checks=[
                    AcceptanceCheck(
                        id="C1",
                        kind="command",
                        description="Run pytest",
                        command="pytest -q",
                    )
                ],
            )
        ],
    )
    store.save_plan(exec_id, plan)
    store.record_approval(
        ApprovalRecord(
            run_id=exec_id,
            target=ApprovalTarget.TASK_PLAN,
            target_id=plan.plan_id,
            target_hash=plan.content_hash,
            approver="human",
            decision=ApprovalDecision.APPROVED,
        )
    )
    store.append_event(
        run_id=exec_id,
        stage="graph",
        event_type="graph.node_paused",
        actor="workflow_engine",
        payload={
            "node": "execute",
            "reason": "Worktree checkout dirty in repo root",
            "pause_kind": "blocked",
        },
    )
    store.append_event(
        run_id=exec_id,
        stage="graph",
        event_type="graph.paused",
        actor="workflow_engine",
        payload={
            "node": "execute",
            "reason": "Worktree checkout dirty in repo root",
            "pause_kind": "blocked",
        },
    )
    store.set_run_status(
        exec_id,
        RunStatus.AWAITING_HUMAN,
        actor="supervisor",
        stage="graph",
        detail={
            "paused_node": "execute",
            "pause_reason": "Worktree checkout dirty in repo root",
            "pause_kind": "blocked",
        },
    )
    exec_proj = build_run_projection(store, tmp_path, exec_id)
    RunProjection.model_validate(exec_proj)
    assert exec_proj["plan_approved"] is True
    assert exec_proj["hitl_banner"] is not None
    assert exec_proj["hitl_banner"]["kind"] == "stage_paused"
    assert exec_proj["hitl_banner"]["failed_node"] == "execute"
    assert exec_proj["hitl_banner"]["detail"] == "Worktree checkout dirty in repo root"


def test_projection_redacts_resynthesis_error_and_workflow_last_error(
    tmp_path: Path,
) -> None:
    """PR #580 P1 #3: resynthesis_error and workflow.last_error never leak raw secrets."""
    store = RunStore(tmp_path / "runs.db")
    jwt_secret = (
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0."
        "dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
    )
    pem_secret = (
        "-----BEGIN RSA PRIVATE KEY-----\n"
        "MIIEowIBAAKCAQEA1234567890\n"
        "-----END RSA PRIVATE KEY-----"
    )
    google_key = "AIzaSyDaGmWKa4JsXZ-HjGw7ISLn_3namBGtQe"

    # 1. resynthesis_error redaction
    resynth_id = store.create_run(
        run_id="run-resynth-secret",
        title="Resynth secret redaction",
        workflow_name="full_sdlc_tdd",
    )
    spec = GoalSpec(
        spec_id="spec-resynth-secret",
        goal="Build API",
        requirements=[
            RequirementItem(id="R1", description="Expose endpoint", acceptance_criteria=["200 OK"])
        ],
    )
    store.save_spec(resynth_id, spec)
    store.append_event(
        run_id=resynth_id,
        stage="align",
        event_type="spec.clarification_note_added",
        actor="human",
        payload={"spec_id": spec.spec_id, "feedback": "Use strict auth"},
    )
    store.append_event(
        run_id=resynth_id,
        stage="align",
        event_type="spec.resynthesis_failed",
        actor="supervisor",
        payload={
            "spec_id": spec.spec_id,
            "error": (
                f"Provider failed: postgres://admin:supersecret99@db.local/app "
                f"dsn=mysql://root:pass1234@host/db jwt={jwt_secret} key={google_key}"
            ),
        },
    )
    resynth_proj = build_run_projection(store, tmp_path, resynth_id)
    RunProjection.model_validate(resynth_proj)
    resynth_err = resynth_proj["resynthesis_error"] or ""
    assert "supersecret99" not in resynth_err
    assert "pass1234" not in resynth_err
    assert jwt_secret not in resynth_err
    assert google_key not in resynth_err
    assert "[REDACTED:" in resynth_err

    # 2. workflow_view["last_error"] and run_failed banner redaction
    failed_id = store.create_run(
        run_id="run-failed-secret",
        title="Failed secret redaction",
        workflow_name="pstack_hillclimb",
    )
    store.append_event(
        run_id=failed_id,
        stage="graph",
        event_type="graph.node_started",
        actor="workflow_engine",
        payload={"node": "hillclimb", "kind": "hillclimb_loop"},
    )
    store.append_event(
        run_id=failed_id,
        stage="graph",
        event_type="graph.failed",
        actor="workflow_engine",
        payload={
            "node": "hillclimb",
            "error": (
                f"Crash loading key {pem_secret} with passwd=hunter299 "
                f"cookie=session_abc123456789"
            ),
        },
    )
    store.set_run_status(failed_id, RunStatus.FAILED, actor="supervisor", stage="graph")
    failed_proj = build_run_projection(store, tmp_path, failed_id)
    RunProjection.model_validate(failed_proj)
    last_error = failed_proj["workflow"]["last_error"] or ""
    banner_detail = (failed_proj["hitl_banner"] or {}).get("detail") or ""
    for text in (last_error, banner_detail):
        assert "MIIEowIBAAKCAQEA1234567890" not in text
        assert "hunter299" not in text
        assert "session_abc123456789" not in text
        assert "[REDACTED" in text


def test_projection_and_summary_promote_created_when_stage_04_is_running(tmp_path: Path) -> None:
    """When STAGE 04 (`execute`) starts before `runs.status` transitions, top badge stays synced."""
    from olympus.web.projection import build_run_summary

    store = RunStore(tmp_path / "stage04_status.db")
    run_id = store.create_run(
        run_id="run-stage04-live",
        title="Stage 04 running while DB row created",
        workflow_name="full_sdlc_tdd",
    )
    store.append_event(
        run_id=run_id,
        stage="graph",
        event_type="graph.node_started",
        actor="workflow_engine",
        payload={"node": "execute", "kind": "orchestrate"},
    )

    proj = build_run_projection(store, tmp_path, run_id)
    validated = RunProjection.model_validate(proj)
    assert validated.status == "running"
    assert validated.status_badge == "running"

    summary = build_run_summary(store, run_id)
    assert summary["status"] == "running"
    assert summary["status_badge"] == "running"

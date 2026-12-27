"""Clean-directory product verification tests: boot, surface, restart, and skips."""

from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest

from olympus.core.contracts import (
    AcceptanceCheck,
    CheckKind,
    DeliverableKind,
    DeliveryCheck,
    GoalSpec,
    TaskNode,
    TaskPlan,
)
from olympus.harness.delivery import run_delivery_checks
from olympus.stages.verify_product import PRODUCT_VERIFIED_EVENT, verify_product_delivery

_WEB_SERVER = """
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ["PORT"])
DB_PATH = os.environ["DB_PATH"]
try:
    with open(DB_PATH, "r", encoding="utf-8") as handle:
        BOOT_STATE = handle.read()
except FileNotFoundError:
    BOOT_STATE = "created"
    with open(DB_PATH, "w", encoding="utf-8") as handle:
        handle.write(BOOT_STATE)

BODY = {body}

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/":
            self.send_response({status})
            self.send_header("Content-Type", {content_type!r})
            self.send_header("Content-Length", str(len(BODY)))
            self.end_headers()
            self.wfile.write(BODY)
        else:
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b'{{"detail":"Not Found"}}')

    def log_message(self, format, *args):
        pass


ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
"""

_API_SERVER = """
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ["PORT"])
PAYLOAD = json.dumps({"status": "ok"}).encode()

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/health":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(PAYLOAD)))
            self.end_headers()
            self.wfile.write(PAYLOAD)
        else:
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b'{"detail":"Not Found"}')

    def log_message(self, format, *args):
        pass


ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
"""


def _write_web_app(workspace: Path, *, status: int) -> None:
    if status == 200:
        body = '("<html><body><h1>blacknote</h1><p>" + BOOT_STATE + "</p></body></html>").encode()'
        content_type = "text/html"
    else:
        body = "b'{\"detail\":\"Not Found\"}'"
        content_type = "application/json"
    source = _WEB_SERVER.format(body=body, status=status, content_type=content_type)
    (workspace / "app.py").write_text(source, encoding="utf-8")


def _spec(kind: DeliverableKind | None) -> GoalSpec:
    return GoalSpec(
        spec_id="spec-product",
        goal="Ship the blacknote product",
        requirements=[
            {
                "id": "R1",
                "description": "Serve the primary product surface",
                "acceptance_criteria": ["GET / returns 200"],
            }
        ],
        deliverable_kind=kind,
    )


def _plan(
    spec: GoalSpec, *, delivery_checks: list[DeliveryCheck] | None = None
) -> TaskPlan:
    return TaskPlan(
        spec_id=spec.spec_id,
        spec_hash=spec.content_hash,
        tasks=[
            TaskNode(
                task_id="T1",
                title="Serve the product",
                objective="Deliver the server entrypoint",
                requirement_refs=["R1"],
                write_scope=["app.py"],
                acceptance_checks=[
                    AcceptanceCheck(
                        id="C1",
                        kind=CheckKind.COMMAND,
                        description="Entrypoint exists",
                        command="test -f app.py",
                    )
                ],
            )
        ],
        delivery_checks=delivery_checks or [],
    )


def _paths(tmp_path: Path) -> tuple[Path, Path]:
    workspace = tmp_path / "repo"
    workspace.mkdir(exist_ok=True)
    run_dir = tmp_path / "run"
    (run_dir / "accepted_overlay").mkdir(parents=True, exist_ok=True)
    return workspace, run_dir


def _verify(tmp_path: Path, *, kind: DeliverableKind | None):
    workspace, run_dir = _paths(tmp_path)
    spec = _spec(kind)
    plan = _plan(spec)
    return verify_product_delivery(
        spec=spec,
        plan=plan,
        workspace_root=workspace,
        overlay_dir=run_dir / "accepted_overlay",
        run_dir=run_dir,
        sandbox_root=tmp_path / "sandboxes",
        boot_timeout_seconds=8.0,
    )


@pytest.mark.parametrize(
    ("kind", "source"),
    [
        (DeliverableKind.WEB_APP, None),
        (DeliverableKind.REST_API, _API_SERVER),
    ],
)
def test_http_kind_boots_primary_surface_and_clean_restart(
    tmp_path: Path,
    kind: DeliverableKind,
    source: str | None,
) -> None:
    workspace, _ = _paths(tmp_path)
    if source is None:
        _write_web_app(workspace, status=200)
    else:
        (workspace / "app.py").write_text(source, encoding="utf-8")

    result = _verify(tmp_path, kind=kind)

    assert result.passed is True, result.failures
    assert result.boot_log_path is not None
    report = json.loads(Path(result.report_path or "").read_text(encoding="utf-8"))
    assert report["passed"] is True and report["deliverable_kind"] == kind.value
    boots = [check for check in report["checks"] if check["name"].startswith("boot-")]
    surfaces = [
        check for check in report["checks"] if check["name"].startswith("primary-surface-")
    ]
    if kind == DeliverableKind.WEB_APP:
        assert any(c["name"] == "browser_suite" and c["status"] == "skipped"
                   for c in result.checks)
    assert len(boots) == 2 and len(surfaces) == 2
    assert all(check["status"] == "passed" for check in boots + surfaces)
    assert boots[0]["port"] != boots[1]["port"]
    for boot in boots:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.5)
            assert probe.connect_ex(("127.0.0.1", boot["port"])) != 0
    # The temp data directory is removed and nothing leaks into the repo.
    assert not Path(report["data_dir"]).exists()
    assert not list(workspace.rglob("*.db"))


def test_web_app_serving_404_on_root_fails_loud_with_artifacts(tmp_path: Path) -> None:
    workspace, _ = _paths(tmp_path)
    _write_web_app(workspace, status=404)

    result = _verify(tmp_path, kind=DeliverableKind.WEB_APP)

    assert result.passed is False
    assert any("GET /" in failure and "404" in failure for failure in result.failures)
    assert result.report_path is not None and Path(result.report_path).is_file()
    assert result.boot_log_path is not None and Path(result.boot_log_path).is_file()
    report = json.loads(Path(result.report_path).read_text(encoding="utf-8"))
    assert report["passed"] is False
    assert any(
        check["name"] == "primary-surface-1" and check["status"] == "failed"
        for check in report["checks"]
    )


def test_web_app_without_entrypoint_fails_loud_listing_files(tmp_path: Path) -> None:
    workspace, _ = _paths(tmp_path)
    (workspace / "README.md").write_text("# nothing to boot\n", encoding="utf-8")

    result = _verify(tmp_path, kind=DeliverableKind.WEB_APP)

    assert result.passed is False
    assert any(
        "No runnable web_app entrypoint" in failure and "README.md" in failure
        for failure in result.failures
    )


@pytest.mark.parametrize("kind", [None, DeliverableKind.CLI, DeliverableKind.LIBRARY])
def test_non_http_deliverables_skip_boot_cleanly(
    tmp_path: Path, kind: DeliverableKind | None
) -> None:
    result = _verify(tmp_path, kind=kind)

    assert result.passed is True
    assert result.boot_log_path is None
    assert any(
        check["name"] == "http_boot" and check["status"] == "skipped_non_http"
        for check in result.checks
    )
    report = json.loads(Path(result.report_path or "").read_text(encoding="utf-8"))
    assert report["deliverable_kind"] == (kind.value if kind else None)


def _checked_delivery(tmp_path: Path, command: str = "printf ok"):
    workspace, run_dir = _paths(tmp_path)
    spec = _spec(DeliverableKind.CLI)
    check = DeliveryCheck(requirement_id="R1", criterion_index=1, command=command)
    plan = _plan(spec, delivery_checks=[check])
    kwargs = dict(
        workspace_root=workspace,
        overlay_dir=run_dir / "accepted_overlay",
        run_dir=run_dir,
        sandbox_root=tmp_path / "sandboxes",
    )
    receipt = run_delivery_checks(plan, **kwargs)
    return dict(spec=spec, plan=plan, delivery_receipt=receipt, **kwargs)


def test_archive_reuses_only_an_identical_round(tmp_path: Path) -> None:
    from hashlib import sha256

    from olympus.stages.verify_product import _archive_verification_round

    for name in ("report.json", "boot.log", "home.png"):
        (tmp_path / name).write_bytes(name.encode())
    hashes = {
        "report": sha256(b"report.json").hexdigest(),
        "boot_log": sha256(b"boot.log").hexdigest(),
    }
    shot = sha256(b"home.png").hexdigest()
    _archive_verification_round(tmp_path, hashes, shot)
    archive = tmp_path / "rounds" / hashes["report"]
    log = archive / "boot.log"
    stamp = log.stat().st_mtime_ns
    _archive_verification_round(tmp_path, hashes, shot)
    assert log.stat().st_mtime_ns == stamp
    log.write_bytes(b"changed")
    with pytest.raises(ValueError):
        _archive_verification_round(tmp_path, hashes, shot)
    assert log.read_bytes() == b"changed"
    log.unlink()
    with pytest.raises(ValueError):
        _archive_verification_round(tmp_path, hashes, shot)
    assert not log.exists()
    log.symlink_to(tmp_path / "boot.log")
    with pytest.raises(ValueError):
        _archive_verification_round(tmp_path, hashes, shot)


def test_precomputed_delivery_receipt_is_not_executed_twice(tmp_path: Path, monkeypatch) -> None:
    args = _checked_delivery(tmp_path)
    monkeypatch.setattr("olympus.stages.verify_product.run_delivery_checks",
                        lambda *a, **kw: pytest.fail("unexpected second execution"))
    result = verify_product_delivery(**args)
    assert result.passed, result.failures
    assert any(c.get("receipt_id") == args["delivery_receipt"]["receipt_id"]
               for c in result.checks)


@pytest.mark.parametrize("fault", [
    "missing", "extra", "unknown", "bool_index", "bool_exit", "no_log", "changed_log",
    "symlink", "plan_hash", "spec_hash", "wrong_version", "changed_code", "id", "header",
])
def test_incomplete_delivery_evidence_is_not_a_product_pass(tmp_path: Path, fault: str) -> None:
    args = _checked_delivery(tmp_path)
    receipt = args["delivery_receipt"]
    row = receipt["results"][0]
    log = args["run_dir"] / "artifacts" / receipt["receipt_id"] / "check-1.log"
    if fault == "missing":
        receipt["results"] = []
    elif fault == "extra":
        receipt["results"].append(row)
    elif fault == "unknown":
        row["requirement_id"] = "unrelated"
    elif fault == "bool_index":
        row["criterion_index"] = True
    elif fault == "bool_exit":
        row["exit_code"] = False
    elif fault == "no_log":
        log.unlink()
    elif fault == "changed_log":
        log.write_text("changed")
    elif fault == "symlink":
        log.symlink_to(log.rename(log.with_suffix(".old")))
    elif fault in ("plan_hash", "spec_hash"):
        receipt[fault] = "sha256:" + "1" * 64
    elif fault == "wrong_version":
        row["delivery_version"] = "sha256:" + "2" * 64
    elif fault == "changed_code":
        (args["overlay_dir"] / "app.py").write_text("print(1)")
    elif fault == "id":
        receipt["receipt_id"] = "../delivery-test"
    else:
        from hashlib import sha256

        log.write_text("command: true")
        row["log_hash"] = sha256(log.read_bytes()).hexdigest()
    result = verify_product_delivery(**args)
    if fault in ("no_log", "changed_log", "symlink", "header"):
        assert any(c["name"] == "delivery_log:1:R1#1" and c["detail"] in result.failures
                   for c in result.checks)
    assert not result.passed
    assert any(c["name"] == "delivery_evidence" and c["status"] == "unverified"
               for c in result.checks)


def test_declared_checks_need_an_actual_receipt(tmp_path: Path, monkeypatch) -> None:
    args = _checked_delivery(tmp_path)
    args.pop("delivery_receipt")
    monkeypatch.setattr("olympus.stages.verify_product.run_delivery_checks",
                        lambda *a, **kw: None)
    result = verify_product_delivery(**args)
    assert not result.passed
    assert any(c["name"] == "delivery_evidence" and c["status"] == "unverified"
               for c in result.checks)


def test_failing_delivery_receipt_blocks_product_pass(tmp_path: Path) -> None:
    result = verify_product_delivery(**_checked_delivery(tmp_path, "exit 1"))
    assert not result.passed
    assert any("Delivery check 1" in failure and "exit" in failure for failure in result.failures)
    assert not any(c["status"] == "unverified" for c in result.checks)


@pytest.mark.parametrize("problem", ["spec", "location", "empty", "missing_assertion"])
def test_wrong_browser_suite_is_unverified(tmp_path: Path, monkeypatch, problem: str) -> None:
    workspace, _ = _paths(tmp_path)
    _write_web_app(workspace, status=200)
    suite = (workspace if problem == "location" else tmp_path) / "invalid.json"
    spec = _spec(DeliverableKind.WEB_APP)
    op = "click" if problem == "missing_assertion" else "visible"
    suite.write_text(json.dumps({
        "spec_hash": "stale" if problem == "spec" else spec.content_hash,
        "before_restart": [] if problem == "empty" else [
            {"expected": "Title", "actions": [{"op": op, "selector": "h1"}]},
        ],
    }))
    monkeypatch.setenv("OLYMPUS_BROWSER_SUITE", str(suite))
    result = _verify(tmp_path, kind=DeliverableKind.WEB_APP)
    assert not result.passed
    assert any(c["name"] == "browser_suite" and c["status"] == "unverified"
               for c in result.checks)


def test_product_verified_event_name_is_stable() -> None:
    assert PRODUCT_VERIFIED_EVENT == "product.verified"


def test_symlink_in_overlay_or_workspace_is_rejected_without_escape(tmp_path: Path) -> None:
    workspace, run_dir = _paths(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("SAFE", encoding="utf-8")
    (workspace / "escape.txt").symlink_to(outside)
    (run_dir / "accepted_overlay" / "escape.txt").write_text("PWNED", encoding="utf-8")

    spec = _spec(DeliverableKind.CLI)
    plan = _plan(spec)
    result = verify_product_delivery(
        spec=spec,
        plan=plan,
        workspace_root=workspace,
        overlay_dir=run_dir / "accepted_overlay",
        run_dir=run_dir,
        sandbox_root=tmp_path / "sandboxes",
        boot_timeout_seconds=4.0,
    )

    assert result.passed is False
    assert outside.read_text(encoding="utf-8") == "SAFE"
    assert any("symlink" in failure.lower() for failure in result.failures)

    # Also reject a symlinked overlay_dir root itself.
    real_overlay = tmp_path / "real_overlay"
    real_overlay.mkdir()
    (real_overlay / "x.txt").write_text("hi", encoding="utf-8")
    link_overlay = tmp_path / "link_overlay"
    link_overlay.symlink_to(real_overlay)
    ws2 = tmp_path / "repo2"
    ws2.mkdir()
    run2 = tmp_path / "run2"
    run2.mkdir()
    res_link = verify_product_delivery(
        spec=spec,
        plan=plan,
        workspace_root=ws2,
        overlay_dir=link_overlay,
        run_dir=run2,
        sandbox_root=tmp_path / "sandboxes",
        boot_timeout_seconds=4.0,
    )
    assert res_link.passed is False
    assert any("symlink" in failure.lower() for failure in res_link.failures)


def test_product_boot_uses_allowlisted_env_and_isolated_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OLYMPUS_TEST_HOST_SECRET", "super-secret-token")
    workspace, _ = _paths(tmp_path)
    (workspace / "app.py").write_text(
        """
import json, os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ["PORT"])
LEAKED = "OLYMPUS_TEST_HOST_SECRET" in os.environ
HOME = os.environ.get("HOME", "")
DATA_DIR = os.environ.get("DATA_DIR", "")
BODY = (
    f"<html><body><h1>ok</h1><p>leaked={LEAKED}</p></body></html>"
    if (not LEAKED and HOME.startswith(DATA_DIR))
    else "LEAKED"
).encode()
STATUS = 200 if (not LEAKED and HOME.startswith(DATA_DIR)) else 500

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(STATUS)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()
        self.wfile.write(BODY)
    def log_message(self, format, *args):
        pass

ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
""",
        encoding="utf-8",
    )

    result = _verify(tmp_path, kind=DeliverableKind.WEB_APP)

    assert result.passed is True, result.failures


def test_json_with_html_substring_fails_web_app_and_html_fails_rest_api(tmp_path: Path) -> None:
    web_dir = tmp_path / "web_case"
    web_dir.mkdir()
    ws_web, _ = _paths(web_dir)
    (ws_web / "app.py").write_text(
        """
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
PORT = int(os.environ["PORT"])
BODY = b'{"html": "<div>not a page</div>"}'
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()
        self.wfile.write(BODY)
    def log_message(self, format, *args): pass
ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
""",
        encoding="utf-8",
    )
    web_res = _verify(web_dir, kind=DeliverableKind.WEB_APP)
    assert web_res.passed is False
    assert any("content-type" in f.lower() for f in web_res.failures)

    api_dir = tmp_path / "api_case"
    api_dir.mkdir()
    ws_api, _ = _paths(api_dir)
    _write_web_app(ws_api, status=200)
    api_res = _verify(api_dir, kind=DeliverableKind.REST_API)
    assert api_res.passed is False
    assert any("non-html" in f.lower() for f in api_res.failures)

    xhtml_dir = tmp_path / "xhtml_case"
    xhtml_dir.mkdir()
    ws_xhtml, _ = _paths(xhtml_dir)
    (ws_xhtml / "app.py").write_text(
        """
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
PORT = int(os.environ["PORT"])
BODY = b"<html><body><h1>xhtml</h1></body></html>"
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/xhtml+xml")
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()
        self.wfile.write(BODY)
    def log_message(self, format, *args): pass
ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
""",
        encoding="utf-8",
    )
    xhtml_res = _verify(xhtml_dir, kind=DeliverableKind.WEB_APP)
    assert xhtml_res.passed is False
    assert any("content-type" in f.lower() for f in xhtml_res.failures)


def test_sleep_entrypoint_cannot_piggyback_on_foreign_listener(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from olympus.stages import verify_product as vp

    class ForeignHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"<html><body><h1>foreign</h1></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    foreign = ThreadingHTTPServer(("127.0.0.1", 0), ForeignHandler)
    foreign_port = int(foreign.server_address[1])
    thread = threading.Thread(target=foreign.serve_forever, daemon=True)
    thread.start()
    try:
        workspace, run_dir = _paths(tmp_path)
        (workspace / "app.py").write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
        monkeypatch.setattr(vp, "_free_port", lambda: foreign_port)
        spec = _spec(DeliverableKind.WEB_APP)
        plan = _plan(spec)
        result = verify_product_delivery(
            spec=spec,
            plan=plan,
            workspace_root=workspace,
            overlay_dir=run_dir / "accepted_overlay",
            run_dir=run_dir,
            sandbox_root=tmp_path / "sandboxes",
            boot_timeout_seconds=1.2,
        )
        assert result.passed is False
        assert any("different process" in f or "did not belong" in f for f in result.failures)
    finally:
        foreign.shutdown()
        foreign.server_close()


def test_restart_persistence_probe_rejects_in_memory_only_app_and_passes_persisted(
    tmp_path: Path,
) -> None:
    def _stateful_spec() -> GoalSpec:
        return GoalSpec(
            spec_id="spec-persist",
            goal="Store items persistently across restarts",
            requirements=[
                {
                    "id": "R1",
                    "description": "Persist items across server restart",
                    "acceptance_criteria": ["POST /items and GET /items survive restart"],
                }
            ],
            deliverable_kind=DeliverableKind.WEB_APP,
            observable_surfaces=["GET /", "POST /items", "GET /items"],
        )

    def _app_source(persist: bool) -> str:
        return f"""
import json, os
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ["PORT"])
DB = Path(os.environ["DB_PATH"])
ITEMS = json.loads(DB.read_text("utf-8")) if ({persist!r} and DB.exists()) else []

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/":
            body = b"<html><body><h1>items</h1></body></html>"
            ctype = "text/html"
        elif self.path == "/items":
            body = json.dumps({{"items": ITEMS}}).encode()
            ctype = "application/json"
        else:
            self.send_response(404); self.end_headers(); return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path != "/items":
            self.send_response(404); self.end_headers(); return
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        ITEMS.append(json.loads(raw))
        if {persist!r}:
            DB.write_text(json.dumps(ITEMS), encoding="utf-8")
        body = json.dumps({{"ok": True}}).encode()
        self.send_response(201)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args): pass

ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
"""

    mem_dir = tmp_path / "mem"
    mem_dir.mkdir()
    ws_mem, run_mem = _paths(mem_dir)
    (ws_mem / "app.py").write_text(_app_source(False), encoding="utf-8")
    spec = _stateful_spec()
    mem_res = verify_product_delivery(
        spec=spec,
        plan=_plan(spec),
        workspace_root=ws_mem,
        overlay_dir=run_mem / "accepted_overlay",
        run_dir=run_mem,
        sandbox_root=mem_dir / "sandboxes",
        boot_timeout_seconds=6.0,
    )
    assert mem_res.passed is False
    assert any("restart persistence failed" in f.lower() for f in mem_res.failures)

    disk_dir = tmp_path / "disk"
    disk_dir.mkdir()
    ws_disk, run_disk = _paths(disk_dir)
    (ws_disk / "app.py").write_text(_app_source(True), encoding="utf-8")
    disk_res = verify_product_delivery(
        spec=spec,
        plan=_plan(spec),
        workspace_root=ws_disk,
        overlay_dir=run_disk / "accepted_overlay",
        run_dir=run_disk,
        sandbox_root=disk_dir / "sandboxes",
        boot_timeout_seconds=6.0,
    )
    assert disk_res.passed is True, disk_res.failures

    # A declared POST /items returning 422 must fail persistence even if boot writes a stamp file.
    bad_dir = tmp_path / "bad_post"
    bad_dir.mkdir()
    ws_bad, run_bad = _paths(bad_dir)
    (ws_bad / "app.py").write_text(
        """
import os
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
PORT = int(os.environ["PORT"])
Path(os.environ["DB_PATH"]).write_text("boot-stamp", encoding="utf-8")
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/":
            body, ctype = b"<html><body><h1>items</h1></body></html>", "text/html"
        elif self.path == "/items":
            body, ctype = b'{"items": []}', "application/json"
        else:
            self.send_response(404); self.end_headers(); return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_POST(self):
        self.send_response(422)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")
    def log_message(self, format, *args): pass
ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
""",
        encoding="utf-8",
    )
    bad_res = verify_product_delivery(
        spec=spec,
        plan=_plan(spec),
        workspace_root=ws_bad,
        overlay_dir=run_bad / "accepted_overlay",
        run_dir=run_bad,
        sandbox_root=bad_dir / "sandboxes",
        boot_timeout_seconds=6.0,
    )
    assert bad_res.passed is False
    assert any("422" in f for f in bad_res.failures)


def test_web_app_linked_assets_pass_valid_and_reject_404_or_html_fallback(
    tmp_path: Path,
) -> None:
    def _asset_server(mode: str) -> str:
        return f"""
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ["PORT"])
MODE = {mode!r}
HTML = (
    b'<!doctype html><html><head>'
    b'<link rel="stylesheet" href="/core/styles.css">'
    b'<link rel="stylesheet" href="https://cdn.example.com/external.css">'
    b'</head><body><h1>App</h1>'
    b'<script type="module" src="/core/app.js"></script>'
    b'<script src="data:text/javascript,void(0)"></script>'
    b'</body></html>'
)

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/":
            code, ctype, body = 200, "text/html; charset=utf-8", HTML
        elif self.path == "/core/styles.css":
            if MODE == "html_fallback":
                code, ctype, body = 200, "text/html; charset=utf-8", HTML
            else:
                code, ctype, body = 200, "text/css; charset=utf-8", b"body {{ margin: 0; }}"
        elif self.path == "/core/app.js":
            if MODE == "missing_js":
                code, ctype, body = 404, "text/plain", b"Not Found"
            else:
                code, ctype, body = 200, "text/javascript", b"console.log('ok');"
        else:
            code, ctype, body = 404, "text/plain", b"Not Found"
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, format, *args): pass

ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
"""

    # 1. Valid local CSS + JS (external CDN & data: URI safely ignored) -> passes.
    ok_dir = tmp_path / "assets_ok"
    ok_dir.mkdir()
    ws_ok, _ = _paths(ok_dir)
    (ws_ok / "app.py").write_text(_asset_server("ok"), encoding="utf-8")
    ok_res = _verify(ok_dir, kind=DeliverableKind.WEB_APP)
    assert ok_res.passed is True, ok_res.failures
    assert any(
        c["name"] == "web-assets-1" and c["status"] == "passed" and "2 linked" in c["detail"]
        for c in ok_res.checks
    )

    # 2. Missing local <script src="/core/app.js"> (404) -> fails loud on web-assets-1.
    miss_dir = tmp_path / "assets_404"
    miss_dir.mkdir()
    ws_miss, _ = _paths(miss_dir)
    (ws_miss / "app.py").write_text(_asset_server("missing_js"), encoding="utf-8")
    miss_res = _verify(miss_dir, kind=DeliverableKind.WEB_APP)
    assert miss_res.passed is False
    assert any(c["name"] == "web-assets-1" and c["status"] == "failed" for c in miss_res.checks)
    assert any("/core/app.js" in f and "404" in f for f in miss_res.failures)

    # 3. SPA HTML fallback returned for /core/styles.css -> fails loud on web-assets-1.
    spa_dir = tmp_path / "assets_html_fallback"
    spa_dir.mkdir()
    ws_spa, _ = _paths(spa_dir)
    (ws_spa / "app.py").write_text(_asset_server("html_fallback"), encoding="utf-8")
    spa_res = _verify(spa_dir, kind=DeliverableKind.WEB_APP)
    assert spa_res.passed is False
    assert any(c["name"] == "web-assets-1" and c["status"] == "failed" for c in spa_res.checks)
    assert any("/core/styles.css" in f and "HTML" in f for f in spa_res.failures)


def test_web_app_browser_render_uncaught_js_error_fails_product_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from olympus.stages import verify_product as vp

    ws, _ = _paths(tmp_path)
    _write_web_app(ws, status=200)

    def _fake_probe(url: str, shot_path: Path) -> tuple[str | None, list[str]]:
        del url
        shot_path.parent.mkdir(parents=True, exist_ok=True)
        shot_path.write_bytes(b"fake-png")
        return str(shot_path), ["ReferenceError: appShell is not defined"]

    monkeypatch.setattr(vp, "_probe_browser_render", _fake_probe)
    result = _verify(tmp_path, kind=DeliverableKind.WEB_APP)
    assert result.passed is False
    assert any(c["name"] == "browser-render" and c["status"] == "failed" for c in result.checks)
    assert any("ReferenceError: appShell is not defined" in f for f in result.failures)


def test_discover_server_command_handles_ts_mjs_nested_and_ignores_barrels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from olympus.stages import verify_product as vp

    # 1. Nested TypeScript server (e.g. src/platform/main.ts) wins over barrel & test files.
    ws_ts = tmp_path / "ts_nested"
    (ws_ts / "src" / "collaboration").mkdir(parents=True)
    (ws_ts / "src" / "platform").mkdir(parents=True)
    (ws_ts / "tests" / "platform").mkdir(parents=True)
    (ws_ts / "src" / "collaboration" / "index.ts").write_text(
        "export const version = '1.0';\n", encoding="utf-8"
    )
    (ws_ts / "tests" / "platform" / "server.ts").write_text(
        "import { createServer } from 'node:http'; createServer().listen(0);\n",
        encoding="utf-8",
    )
    (ws_ts / "src" / "platform" / "main.ts").write_text(
        "import { createServer } from 'node:http';\n"
        "const srv = createServer((_req, res) => res.end('ok'));\n"
        "if (process.argv[1]) srv.listen(Number(process.env.PORT ?? 3000));\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        vp.shutil, "which", lambda name: "/usr/bin/node" if name == "node" else None
    )
    monkeypatch.setattr(vp, "_node_supports_strip_types", lambda _bin: True)
    cmd = vp._discover_server_command(ws_ts)
    assert cmd is not None
    assert cmd.argv == ("/usr/bin/node", "--experimental-strip-types", "src/platform/main.ts")
    assert cmd.label == "node --experimental-strip-types src/platform/main.ts"

    # 2. Older Node (<22.6) falls back cleanly to tsx for .ts entrypoints.
    monkeypatch.setattr(vp, "_node_supports_strip_types", lambda _bin: False)
    monkeypatch.setattr(
        vp.shutil,
        "which",
        lambda name: f"/usr/bin/{name}" if name in {"node", "tsx"} else None,
    )
    tsx_cmd = vp._discover_server_command(ws_ts)
    assert tsx_cmd is not None and tsx_cmd.argv == ("/usr/bin/tsx", "src/platform/main.ts")

    # 3. Pure library, comment-only, and stub factory files must NOT trigger false discovery.
    ws_lib = tmp_path / "lib_only"
    (ws_lib / "src" / "lib").mkdir(parents=True)
    (ws_lib / "src" / "lib" / "index.ts").write_text(
        "// createServer().listen(3000)\nconst doc = 'createServer().listen(3000)';\n",
        encoding="utf-8",
    )
    (ws_lib / "services" / "api" / "src").mkdir(parents=True)
    (ws_lib / "services" / "api" / "src" / "server.mjs").write_text(
        "export function createServer() { return {}; }\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(vp, "_node_supports_strip_types", lambda _bin: True)
    assert vp._discover_server_command(ws_lib) is None

    # 4. Root .mjs/.ts entrypoints require a real server listener signal (library barrels skipped).
    ws_mjs = tmp_path / "root_mjs"
    ws_mjs.mkdir()
    (ws_mjs / "index.ts").write_text("export const version = '1.0';\n", encoding="utf-8")
    (ws_mjs / "main.mjs").write_text("// server.listen(3000)\nexport {};\n", encoding="utf-8")
    assert vp._discover_server_command(ws_mjs) is None

    (ws_mjs / "server.mjs").write_text(
        "import { createServer } from 'node:http'; createServer().listen(3000);\n",
        encoding="utf-8",
    )
    mjs_cmd = vp._discover_server_command(ws_mjs)
    assert mjs_cmd is not None and mjs_cmd.argv == ("/usr/bin/node", "server.mjs")

    # Root pure-library index.ts must not shadow a real nested server entrypoint.
    ws_shadow = tmp_path / "root_barrel_and_nested"
    (ws_shadow / "src" / "platform").mkdir(parents=True)
    (ws_shadow / "index.ts").write_text(
        "export * from './src/platform/main.ts';\n", encoding="utf-8"
    )
    (ws_shadow / "src" / "platform" / "main.ts").write_text(
        "import { createServer } from 'node:http'; createServer().listen(3000);\n",
        encoding="utf-8",
    )
    shadow_cmd = vp._discover_server_command(ws_shadow)
    assert shadow_cmd is not None
    assert shadow_cmd.argv == (
        "/usr/bin/node",
        "--experimental-strip-types",
        "src/platform/main.ts",
    )


def test_web_app_boots_nested_python_and_typescript_entrypoints_end_to_end(tmp_path: Path) -> None:
    import shutil

    from olympus.stages import verify_product as vp

    # 1. Nested Python server (src/platform/main.py) boots, serves HTML, and survives restart.
    py_dir = tmp_path / "nested_py"
    py_dir.mkdir()
    ws_py, _ = _paths(py_dir)
    (ws_py / "src" / "platform").mkdir(parents=True)
    py_body = '("<html><body><h1>nested-py</h1><p>" + BOOT_STATE + "</p></body></html>").encode()'
    (ws_py / "src" / "platform" / "main.py").write_text(
        _WEB_SERVER.format(body=py_body, status=200, content_type="text/html"),
        encoding="utf-8",
    )
    py_res = _verify(py_dir, kind=DeliverableKind.WEB_APP)
    assert py_res.passed is True, py_res.failures
    assert any(
        c["name"] == "discovery" and "src/platform/main.py" in c["detail"]
        for c in py_res.checks
    )

    # 2. Nested TypeScript server (src/platform/main.ts) boots & serves HTML on Node >= 22.6.
    node = shutil.which("node")
    if node is not None and vp._node_supports_strip_types(node):
        ts_dir = tmp_path / "nested_ts"
        ts_dir.mkdir()
        ws_ts, _ = _paths(ts_dir)
        (ws_ts / "src" / "collaboration").mkdir(parents=True)
        (ws_ts / "src" / "platform").mkdir(parents=True)
        (ws_ts / "src" / "collaboration" / "index.ts").write_text(
            "export const APP_TITLE: string = 'nested-ts';\n",
            encoding="utf-8",
        )
        (ws_ts / "src" / "platform" / "main.ts").write_text(
            "import { createServer } from 'node:http';\n"
            "import { APP_TITLE } from '../collaboration/index.ts';\n"
            "const port: number = Number(process.env.PORT ?? 3000);\n"
            "const host: string = process.env.HOST ?? '127.0.0.1';\n"
            "const body: string = "
            "`<!doctype html><html><body><h1>${APP_TITLE}</h1></body></html>`;\n"
            "const server = createServer((req, res) => {\n"
            "  if (req.url === '/') {\n"
            "    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });\n"
            "    res.end(body);\n"
            "  } else {\n"
            "    res.writeHead(404);\n"
            "    res.end();\n"
            "  }\n"
            "});\n"
            "server.listen(port, host);\n",
            encoding="utf-8",
        )
        ts_res = _verify(ts_dir, kind=DeliverableKind.WEB_APP)
        assert ts_res.passed is True, ts_res.failures
        assert any(
            c["name"] == "discovery"
            and c["detail"] == "node --experimental-strip-types src/platform/main.ts"
            for c in ts_res.checks
        )
        assert len([c for c in ts_res.checks if c["name"].startswith("boot-")]) == 2


def _seed_case(tmp_path: Path, name: str, files: dict[str, str]) -> Path:
    case_dir = tmp_path / name
    case_dir.mkdir()
    ws, _ = _paths(case_dir)
    for rel, content in files.items():
        target = ws / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return case_dir


def test_desktop_rejects_in_memory_stub_empty_and_json_api_only(tmp_path: Path) -> None:
    # 1. Exact reproduction: pure in-memory desktop view-model stub + JSON API backend, zero UI.
    stub_dir = _seed_case(tmp_path, "stub_case", {
        "package.json": json.dumps({"name": "office", "scripts": {"test": "node --test"}}),
        "apps/desktop/src/main.mjs": (
            'export function render() { return { screen: "login", title: "Office", lines: [] }; }\n'
        ),
        "services/office-api/src/server.mjs": "export function createServer() { return {}; }\n",
    })
    stub_res = _verify(stub_dir, kind=DeliverableKind.DESKTOP)
    assert stub_res.passed is False
    assert any(c["name"] == "desktop_surface" and c["status"] == "failed" for c in stub_res.checks)
    assert any("desktop" in f.lower() and "in-memory stub" in f.lower() for f in stub_res.failures)

    # 2. Empty workspace with deliverable_kind=desktop must fail closed.
    empty_res = _verify(_seed_case(tmp_path, "empty_case", {}), kind=DeliverableKind.DESKTOP)
    assert empty_res.passed is False
    assert any(c["name"] == "desktop_surface" and c["status"] == "failed" for c in empty_res.checks)

    # 3. Backend-only JSON HTTP server cannot impersonate a desktop GUI.
    api_dir = _seed_case(tmp_path, "json_api_case", {"app.py": _API_SERVER})
    api_res = _verify(api_dir, kind=DeliverableKind.DESKTOP)
    assert api_res.passed is False
    assert any(c["name"] == "primary-surface-1" and c["status"] == "failed" for c in api_res.checks)


def test_desktop_rejects_spoofed_comments_test_html_and_broken_manifests(tmp_path: Path) -> None:
    # 1. Comments, string literals, test-only HTML, unused GUI imports, and broken Python syntax.
    spoof_dir = _seed_case(tmp_path, "spoof_case", {
        "tests/fixtures/mock.html": "<!doctype html><html><body><h1>test only</h1></body></html>",
        "fake_electron.js": (
            '// new BrowserWindow(); win.loadFile("index.html");\n'
            'const hint = "new BrowserWindow(); win.loadFile(\'index.html\')";\n'
        ),
        "fake_py.py": (
            '# import tkinter as tk; tk.Tk().mainloop()\n'
            '"""from PySide6.QtWidgets import QApplication"""\nimport tkinter\nVALUE = 1\n'
        ),
        "broken_py.py": "import tkinter as tk\ndef broken(:\n    tk.Tk()\n",
    })
    spoof_res = _verify(spoof_dir, kind=DeliverableKind.DESKTOP)
    assert spoof_res.passed is False
    assert any("SyntaxError" in f for f in spoof_res.failures)

    # 2. Broken Electron manifest declaring a missing main file must fail fast without HTTP boot.
    broken_elec = _seed_case(tmp_path, "broken_electron", {
        "package.json": json.dumps({
            "name": "broken", "main": "src/missing.js",
            "scripts": {"start": "electron ."}, "devDependencies": {"electron": "^30.0.0"},
        }),
    })
    elec_res = _verify(broken_elec, kind=DeliverableKind.DESKTOP)
    assert elec_res.passed is False and elec_res.boot_log_path is None
    assert any("src/missing.js" in f for f in elec_res.failures)

    # 3. Electron calling loadFile() with non-HTML content in index.html must fail closed.
    no_html = _seed_case(tmp_path, "electron_no_html", {
        "package.json": json.dumps({
            "name": "app", "main": "main.js", "devDependencies": {"electron": "^30.0.0"},
        }),
        "main.js": (
            'const { BrowserWindow } = require("electron");\n'
            'const win = new BrowserWindow({}); win.loadFile("index.html");\n'
        ),
        "index.html": '{"not": "html"}',
    })
    no_html_res = _verify(no_html, kind=DeliverableKind.DESKTOP)
    assert no_html_res.passed is False
    assert any("HTML renderer" in f for f in no_html_res.failures)


def test_desktop_accepts_electron_tauri_native_gui_and_local_html_shell(tmp_path: Path) -> None:
    # 1. Valid Electron monorepo with HTML renderer.
    elec_dir = _seed_case(tmp_path, "valid_electron", {
        "apps/desktop/package.json": json.dumps({
            "name": "office-desktop", "main": "src/main.js", "devDependencies": {"electron": "^30"},
        }),
        "apps/desktop/src/main.js": (
            'const { app, BrowserWindow } = require("electron");\n'
            "app.whenReady().then(() => {\n"
            "  const win = new BrowserWindow({ width: 1200, height: 800 });\n"
            '  win.loadFile("../renderer/index.html");\n});\n'
        ),
        "apps/desktop/renderer/index.html": (
            "<!doctype html><html><body><main><h1>Office Desktop</h1></main></body></html>"
        ),
    })
    elec_res = _verify(elec_dir, kind=DeliverableKind.DESKTOP)
    assert elec_res.passed is True, elec_res.failures
    assert elec_res.boot_log_path is None
    assert any(c["name"] == "desktop_surface" and c["status"] == "passed" for c in elec_res.checks)
    assert any(c["name"] == "desktop_renderer" and c["status"] == "passed" for c in elec_res.checks)
    if elec_res.screenshot_path is not None:
        assert Path(elec_res.screenshot_path).is_file() and elec_res.screenshot_sha256 is not None

    # 2. Valid Tauri config + HTML renderer.
    tauri_dir = _seed_case(tmp_path, "valid_tauri", {
        "src-tauri/tauri.conf.json": json.dumps({"productName": "OfficeTauri"}),
        "index.html": "<!doctype html><html><body><h1>Tauri App</h1></body></html>",
    })
    tauri_res = _verify(tauri_dir, kind=DeliverableKind.DESKTOP)
    assert tauri_res.passed is True, tauri_res.failures
    assert any(
        c["name"] == "desktop_renderer" and c["status"] == "passed" for c in tauri_res.checks
    )

    # 3. Valid native Python GUI (Tkinter + PySide6 class).
    tk_dir = _seed_case(tmp_path, "valid_tkinter", {
        "desktop_app.py": "import tkinter as tk\nroot = tk.Tk()\nroot.mainloop()\n",
    })
    tk_res = _verify(tk_dir, kind=DeliverableKind.DESKTOP)
    assert tk_res.passed is True, tk_res.failures
    assert any(
        c["name"] == "desktop_runtime" and c["status"] == "skipped_no_display"
        for c in tk_res.checks
    )

    qt_dir = _seed_case(tmp_path, "valid_pyside", {
        "main.py": (
            "from PySide6.QtWidgets import QApplication, QMainWindow\n"
            "class MainWin(QMainWindow): pass\napp = QApplication([])\n"
        ),
    })
    assert _verify(qt_dir, kind=DeliverableKind.DESKTOP).passed is True

    # 4. Valid runnable local HTML UI desktop shell (boots twice, verifies HTML & restart).
    shell_dir = _seed_case(tmp_path, "local_html_shell", {})
    _write_web_app(shell_dir / "repo", status=200)
    shell_res = _verify(shell_dir, kind=DeliverableKind.DESKTOP)
    assert shell_res.passed is True, shell_res.failures
    assert shell_res.boot_log_path is not None
    assert len([c for c in shell_res.checks if c["name"].startswith("boot-")]) == 2
    assert len([c for c in shell_res.checks if c["name"].startswith("primary-surface-")]) == 2


def test_desktop_electron_load_url_requires_live_html_server(tmp_path: Path) -> None:
    elec_files = {
        "apps/desktop/package.json": json.dumps({
            "name": "url-app", "main": "main.js", "dependencies": {"electron": "^30"},
        }),
        "apps/desktop/main.js": (
            'const { BrowserWindow } = require("electron");\n'
            'const win = new BrowserWindow({}); win.loadURL("http://127.0.0.1:3000");\n'
        ),
        # Unrelated docs HTML must never short-circuit loadURL() server verification.
        "docs/guide.html": "<!doctype html><html><body><h1>Docs</h1></body></html>",
    }
    res_fail = _verify(
        _seed_case(tmp_path, "load_url_no_srv", elec_files), kind=DeliverableKind.DESKTOP
    )
    assert res_fail.passed is False
    assert any("loadURL()" in f for f in res_fail.failures)

    with_srv = _seed_case(tmp_path, "load_url_with_srv", elec_files)
    _write_web_app(with_srv / "repo", status=200)
    res_ok = _verify(with_srv, kind=DeliverableKind.DESKTOP)
    assert res_ok.passed is True, res_ok.failures
    assert res_ok.boot_log_path is not None


def test_desktop_shells_validate_declared_renderer_targets_and_reject_unrelated_docs(
    tmp_path: Path,
) -> None:
    doc_html = "<!doctype html><html><body><h1>Unrelated Docs</h1></body></html>"
    app_html = "<!doctype html><html><body><main><h1>Real App</h1></main></body></html>"

    # 1. Electron loadFile pointing to a missing file must fail even if docs/guide.html exists.
    elec_missing = _seed_case(tmp_path, "elec_missing_target", {
        "apps/desktop/package.json": json.dumps({
            "name": "app", "main": "src/main.js", "devDependencies": {"electron": "^30"},
        }),
        "apps/desktop/src/main.js": (
            'const { BrowserWindow } = require("electron");\n'
            'const win = new BrowserWindow({}); win.loadFile("../renderer/missing.html");\n'
        ),
        "docs/guide.html": doc_html,
    })
    res = _verify(elec_missing, kind=DeliverableKind.DESKTOP)
    assert res.passed is False
    assert any("missing.html" in f for f in res.failures)

    # Electron path.join(__dirname, ...) resolves real target and passes.
    elec_join = _seed_case(tmp_path, "elec_path_join_ok", {
        "apps/desktop/package.json": json.dumps({
            "name": "app", "main": "src/main.js", "devDependencies": {"electron": "^30"},
        }),
        "apps/desktop/src/main.js": (
            'const path = require("path");\n'
            'const { BrowserWindow } = require("electron");\n'
            'const htmlEntry = path.join(__dirname, "..", "renderer", "app.html");\n'
            "const win = new BrowserWindow({}); win.loadFile(htmlEntry);\n"
        ),
        "apps/desktop/renderer/app.html": app_html,
    })
    res_join = _verify(elec_join, kind=DeliverableKind.DESKTOP)
    assert res_join.passed is True, res_join.failures

    # 2. Tauri build.frontendDist pointing to missing dir must fail despite docs/guide.html.
    tauri_missing = _seed_case(tmp_path, "tauri_missing_dist", {
        "src-tauri/tauri.conf.json": json.dumps({"build": {"frontendDist": "../dist"}}),
        "docs/guide.html": doc_html,
    })
    res_tauri_fail = _verify(tauri_missing, kind=DeliverableKind.DESKTOP)
    assert res_tauri_fail.passed is False
    assert any("frontendDist" in f for f in res_tauri_fail.failures)

    tauri_ok = _seed_case(tmp_path, "tauri_valid_dist", {
        "src-tauri/tauri.conf.json": json.dumps({"build": {"frontendDist": "../dist"}}),
        "dist/index.html": app_html,
        "docs/guide.html": doc_html,
    })
    res_tauri_ok = _verify(tauri_ok, kind=DeliverableKind.DESKTOP)
    assert res_tauri_ok.passed is True, res_tauri_ok.failures
    assert any(
        c["name"] == "desktop_renderer" and "dist/index.html" in c["detail"]
        for c in res_tauri_ok.checks
    )

    # Tauri without frontendDist still rejects unrelated docs/guide.html.
    tauri_docs_only = _seed_case(tmp_path, "tauri_docs_only", {
        "src-tauri/tauri.conf.json": json.dumps({"productName": "DocsOnly"}),
        "docs/guide.html": doc_html,
    })
    assert _verify(tauri_docs_only, kind=DeliverableKind.DESKTOP).passed is False

    # 3. Wails frontend:dir missing vs valid.
    wails_missing = _seed_case(tmp_path, "wails_missing_fe", {
        "wails.json": json.dumps({"name": "app", "frontend:dir": "frontend"}),
        "docs/guide.html": doc_html,
    })
    res_wails_fail = _verify(wails_missing, kind=DeliverableKind.DESKTOP)
    assert res_wails_fail.passed is False
    assert any("frontend:dir" in f for f in res_wails_fail.failures)

    wails_ok = _seed_case(tmp_path, "wails_valid_fe", {
        "wails.json": json.dumps({"name": "app", "frontend:dir": "frontend"}),
        "frontend/dist/index.html": app_html,
    })
    assert _verify(wails_ok, kind=DeliverableKind.DESKTOP).passed is True

    # 4. Neutralino documentRoot/url missing vs valid.
    neu_missing = _seed_case(tmp_path, "neu_missing_res", {
        "neutralino.config.json": json.dumps({
            "documentRoot": "/resources/", "url": "/app.html",
        }),
        "resources/index.html": app_html,
        "docs/guide.html": doc_html,
    })
    res_neu_fail = _verify(neu_missing, kind=DeliverableKind.DESKTOP)
    assert res_neu_fail.passed is False
    assert any("/app.html" in f for f in res_neu_fail.failures)

    neu_ok = _seed_case(tmp_path, "neu_valid_res", {
        "neutralino.config.json": json.dumps({
            "documentRoot": "/resources/", "url": "/resources/index.html",
        }),
        "resources/index.html": app_html,
    })
    assert _verify(neu_ok, kind=DeliverableKind.DESKTOP).passed is True


def test_desktop_renderer_uncaught_js_error_fails_product_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from olympus.stages import verify_product as vp

    elec_dir = _seed_case(tmp_path, "desktop_js_error", {
        "package.json": json.dumps({
            "name": "app", "main": "main.js", "devDependencies": {"electron": "^30"},
        }),
        "main.js": (
            'const { BrowserWindow } = require("electron");\n'
            'const win = new BrowserWindow({}); win.loadFile("index.html");\n'
        ),
        "index.html": "<!doctype html><html><body><h1>Desktop</h1></body></html>",
    })

    def _fake_probe(url: str, shot_path: Path) -> tuple[str | None, list[str]]:
        del url
        shot_path.parent.mkdir(parents=True, exist_ok=True)
        shot_path.write_bytes(b"fake-png")
        return str(shot_path), ["ReferenceError: desktopShell is not defined"]

    monkeypatch.setattr(vp, "_probe_browser_render", _fake_probe)
    result = _verify(elec_dir, kind=DeliverableKind.DESKTOP)
    assert result.passed is False
    assert any(c["name"] == "browser-render" and c["status"] == "failed" for c in result.checks)
    assert any("ReferenceError: desktopShell is not defined" in f for f in result.failures)


def test_probe_browser_render_preserves_error_diagnostics_on_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib
    import types

    from olympus.stages import verify_product as vp

    class _FailingChromium:
        def launch(self) -> None:
            raise RuntimeError("Executable doesn't exist at /ms-playwright/chromium")

    class _FailingPlaywrightCtx:
        chromium = _FailingChromium()

        def __enter__(self) -> _FailingPlaywrightCtx:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    fake_sync_api = types.SimpleNamespace(sync_playwright=lambda: _FailingPlaywrightCtx())
    monkeypatch.setattr(
        vp.importlib.util,
        "find_spec",
        lambda name: object() if name == "playwright" else None,
    )
    real_import = importlib.import_module
    monkeypatch.setattr(
        vp.importlib,
        "import_module",
        lambda name, package=None: (
            fake_sync_api if name == "playwright.sync_api" else real_import(name, package)
        ),
    )

    shot, errors = vp._probe_browser_render("http://127.0.0.1:9999", tmp_path / "shot.png")
    assert shot is None
    assert len(errors) == 1
    assert "RuntimeError" in errors[0]
    assert "Executable doesn't exist" in errors[0]

    # When wired into desktop verification, screenshot check records status='error' with reason,
    # never silently downgrading to unexplained 'skipped'.
    elec_dir = _seed_case(tmp_path, "desktop_shot_error", {
        "package.json": json.dumps({
            "name": "app", "main": "main.js", "devDependencies": {"electron": "^30"},
        }),
        "main.js": (
            'const { BrowserWindow } = require("electron");\n'
            'const win = new BrowserWindow({}); win.loadFile("index.html");\n'
        ),
        "index.html": "<!doctype html><html><body><h1>Desktop</h1></body></html>",
    })
    result = _verify(elec_dir, kind=DeliverableKind.DESKTOP)
    shot_checks = [c for c in result.checks if c["name"] == "screenshot"]
    assert len(shot_checks) == 1
    assert shot_checks[0]["status"] == "error"
    assert "Executable doesn't exist" in shot_checks[0]["detail"]

"""Real-Chromium black-box contract tests for the Vision QA harness."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from tests.evals.vision_qa.cli import _send_rpc, start_session

_FIXTURE_HTML = """<!doctype html>
<html>
<head>
  <meta charset="utf-8" />
  <title>Vision QA Fixture</title>
  <style>
    body { margin: 0; padding: 40px; font-family: sans-serif; background: #ffffff; color: #111; }
    #box { width: 400px; height: 48px; font-size: 20px; padding: 8px; }
    #go {
      position: absolute; left: 40px; top: 140px; width: 220px; height: 60px;
      font-size: 20px; background: #2563eb; color: #fff; border: 0;
    }
    #failbtn {
      position: absolute; left: 300px; top: 140px; width: 220px; height: 60px;
      font-size: 20px; background: #dc2626; color: #fff; border: 0;
    }
    #status {
      position: absolute; left: 40px; top: 240px; font-size: 36px; font-weight: 700;
      width: 700px; height: 120px; background: #f1f5f9; padding: 16px;
    }
    .hidden-secret-dom { display: none; }
  </style>
</head>
<body>
  <div class="hidden-secret-dom">SECRET_DOM_TOKEN_NEVER_LEAK_TO_ACTOR</div>
  <input id="box" type="text" placeholder="Type here" />
  <button id="go">Submit Async</button>
  <button id="failbtn">Trigger 500</button>
  <div id="status">IDLE</div>
  <script>
    document.getElementById("go").addEventListener("click", () => {
      const val = document.getElementById("box").value;
      setTimeout(() => {
        const el = document.getElementById("status");
        el.style.background = "#16a34a";
        el.style.color = "#ffffff";
        el.textContent = "DONE: " + val;
      }, 900);
    });
    document.getElementById("failbtn").addEventListener("click", async () => {
      console.error("SIDE_CAR_CONSOLE_ERR_MARKER");
      await fetch("/api/boom");
    });
  </script>
</body>
</html>
"""


class _FixtureHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/api/boom":
            body = b'{"error":"synthetic 500"}'
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        body = _FIXTURE_HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format: str, *_args: object) -> None:
        return


def test_vision_qa_blackbox_isolation_and_artifacts(tmp_path: Path) -> None:
    """Verify pure-vision actions, zero DOM/sidecar leakage, wait-change, and report generation."""
    server = HTTPServer(("127.0.0.1", 0), _FixtureHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    session_dir = tmp_path / "journey_smoke"
    try:
        started = start_session(
            url=f"http://127.0.0.1:{port}/",
            out_dir=session_dir,
            journey_id="J0_smoke",
            width=1280,
            height=720,
        )
        assert started["ok"] is True
        assert Path(started["actor_image"]).exists()

        r_focus = _send_rpc(
            session_dir,
            {"cmd": "click", "x": 160, "y": 64, "note": "聚焦输入框"},
        )
        assert r_focus["ok"] is True
        assert Path(r_focus["act_image"]).exists()

        r_type = _send_rpc(
            session_dir,
            {"cmd": "type", "text": "黑盒测试 OK", "note": "输入中文测试"},
        )
        assert r_type["ok"] is True

        r_submit = _send_rpc(
            session_dir,
            {"cmd": "click", "x": 150, "y": 170, "settle_ms": 150, "note": "点击异步提交"},
        )
        assert r_submit["ok"] is True

        r_wait = _send_rpc(
            session_dir,
            {
                "cmd": "wait_change",
                "poll_s": 0.3,
                "max_wait_s": 8.0,
                "settle_s": 0.3,
                "threshold": 0.005,
                "note": "等待异步变绿",
            },
        )
        assert r_wait["ok"] is True
        assert r_wait["changed"] is True
        assert r_wait["timed_out"] is False

        r_fail = _send_rpc(
            session_dir,
            {"cmd": "click", "x": 400, "y": 170, "settle_ms": 500, "note": "触发后台报错"},
        )
        assert r_fail["ok"] is True
        actor_blob = json.dumps([started, r_focus, r_type, r_submit, r_wait, r_fail])
        assert "SECRET_DOM_TOKEN_NEVER_LEAK_TO_ACTOR" not in actor_blob
        assert "SIDE_CAR_CONSOLE_ERR_MARKER" not in actor_blob
        assert "/api/boom" not in actor_blob

        r_finding = _send_rpc(
            session_dir,
            {
                "cmd": "record_finding",
                "severity": "P1",
                "title": "点击红色按钮后页面无反馈",
                "detail": "点击 (400, 170) 后视觉无变化，疑似请求静默失败。",
            },
        )
        assert r_finding["ok"] is True
        assert r_finding["finding_id"] == "DEF-001"

        fin = _send_rpc(
            session_dir,
            {"cmd": "finish", "status": "FAIL", "summary": "Smoke detected silent failure."},
        )
        assert fin["ok"] is True
        assert fin["status"] == "FAIL"
        assert fin["findings_count"] == 1
        assert fin["forensic_errors_count"] >= 2

        video_path = Path(fin["video_path"])
        report_path = Path(fin["report_path"])
        forensics_path = Path(fin["forensics_path"])
        assert video_path.exists() and video_path.stat().st_size > 1000
        assert report_path.exists()
        assert forensics_path.exists()

        forensics_data = json.loads(forensics_path.read_text(encoding="utf-8"))
        kinds = {ev["kind"] for ev in forensics_data}
        assert "console_error" in kinds
        assert "http_error" in kinds
        assert "tab_opened" not in kinds

        report_text = report_path.read_text(encoding="utf-8")
        assert "DEF-001" in report_text
        assert "SIDE_CAR_CONSOLE_ERR_MARKER" in report_text
        assert "/api/boom" in report_text
        assert "video.webm" in report_text
        runtime_after = json.loads(
            (session_dir / "session_runtime.json").read_text(encoding="utf-8")
        )
        assert runtime_after.get("closed") is True
    finally:
        server.shutdown()


def test_vision_qa_unclosed_session_flushes_forensics_and_reaps_daemon(tmp_path: Path) -> None:
    """Even when a Verifier skips `finish`, forensics are already on disk and daemon is reaped."""
    from olympus.core.verification_contracts import AcceptanceCriterion, AcceptanceSpec
    from olympus.harness.verification_runner import parse_verifier_receipt_output
    from olympus.harness.vision_qa.client import _pid_alive

    server = HTTPServer(("127.0.0.1", 0), _FixtureHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    artifacts_dir = tmp_path / "artifacts"
    session_dir = artifacts_dir / "vision_qa" / "abandoned"
    try:
        started = start_session(
            url=f"http://127.0.0.1:{port}/",
            out_dir=session_dir,
            journey_id="J_abandoned",
            width=1280,
            height=720,
        )
        assert started["ok"] is True
        daemon_pid = int(started["pid"])
        assert daemon_pid > 0

        # Initial empty forensics file must already exist on startup.
        forensics_path = session_dir / "sidecar_forensics.json"
        assert forensics_path.is_file()
        assert json.loads(forensics_path.read_text(encoding="utf-8")) == []

        # Trigger console_error + HTTP 500 and intentionally DO NOT call `finish`.
        r_fail = _send_rpc(
            session_dir,
            {
                "cmd": "click",
                "x": 400,
                "y": 170,
                "settle_ms": 500,
                "note": "触发 500 但不调 finish",
            },
        )
        assert r_fail["ok"] is True

        flushed = json.loads(forensics_path.read_text(encoding="utf-8"))
        assert any(ev.get("kind") == "console_error" for ev in flushed)
        assert any(
            ev.get("kind") == "http_error" and ev.get("detail", {}).get("status") == 500
            for ev in flushed
        )

        # Fake verifier claims PASS citing the already-persisted PNG without calling finish.
        spec = AcceptanceSpec(
            project_slug="demo-abandoned",
            task_summary="Check UI page",
            criteria=[
                AcceptanceCriterion(
                    criterion_id="AC-1",
                    title="Page works",
                    description="No errors",
                    must_verify=True,
                )
            ],
        )
        raw_json = json.dumps(
            {
                "summary": "Claiming pass without calling finish",
                "items": [
                    {
                        "item_id": "AC-1",
                        "source": "acceptance_spec",
                        "title": "Page works",
                        "status": "passed",
                        "evidence_ref": str(Path(r_fail["actor_image"]).resolve()),
                        "observed": "Screenshot saved",
                    }
                ],
                "findings": [],
                "artifact_paths": [str(Path(r_fail["actor_image"]).resolve())],
                "unverified_dependencies": [],
            }
        )
        receipt, warnings = parse_verifier_receipt_output(
            f"```json\n{raw_json}\n```",
            run_id="run-abandoned",
            project_slug="demo-abandoned",
            round_index=1,
            risk_tier="standard",
            acceptance_spec_hash=spec.content_hash,
            holdout_manifest_hash="holdout-1",
            isolation_level="os_bwrap",
            verifier_driver="pi",
            verifier_model="test",
            unavailable_dep_names=[],
            artifacts_dir=artifacts_dir,
            acceptance_spec=spec,
        )
        assert receipt.verdict == "fail"
        assert len(receipt.blocking_findings) >= 2
        assert not _pid_alive(daemon_pid)
        assert any("reaped lingering Vision QA session" in w for w in warnings)
    finally:
        server.shutdown()

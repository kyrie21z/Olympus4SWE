"""Playwright regression tests for ArchitectureGraph / WorkflowTopology label & viewport fit."""

from __future__ import annotations

import importlib
import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest
import uvicorn

from olympus.core.store import RunStore
from olympus.web.server import AriadneApp, create_fastapi_app

playwright = (
    importlib.import_module("playwright.sync_api")
    if os.environ.get("OLYMPUS_REQUIRE_BROWSER_TESTS") == "1"
    else pytest.importorskip("playwright.sync_api")
)


def _start_server(tmp_path: Path) -> dict[str, Any]:
    repo = tmp_path / "workspace"
    repo.mkdir(parents=True, exist_ok=True)
    store = RunStore(repo / ".olympus" / "state.db")
    for wf in ("spec_deliberate", "deliberative_blueprint", "full_sdlc_tdd"):
        store.create_run(
            run_id=f"run-{wf}",
            title=f"Workflow {wf}",
            workflow_name=wf,
        )
    app = AriadneApp(store=store, workspace_root=repo, olympus_home=tmp_path / "olympus-home")
    server = uvicorn.Server(
        uvicorn.Config(
            create_fastapi_app(app),
            host="127.0.0.1",
            port=0,
            log_level="warning",
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10.0
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("uvicorn server did not start within 10s")
        time.sleep(0.01)
    assert server.servers
    port = server.servers[0].sockets[0].getsockname()[1]
    return {"url": f"http://127.0.0.1:{port}", "server": server, "thread": thread}


@pytest.fixture
def graph_server(tmp_path: Path):
    ctx = _start_server(tmp_path)
    try:
        yield ctx["url"]
    finally:
        ctx["server"].should_exit = True
        ctx["thread"].join(timeout=10.0)


@pytest.fixture
def browser():
    with playwright.sync_playwright() as runtime:
        chrome_path = os.environ.get("CHROME_PATH")
        instance = runtime.chromium.launch(executable_path=chrome_path or None)
        try:
            yield instance
        finally:
            instance.close()


_MEASURE_GRAPH_JS = """() => {
  const island = document.querySelector('[data-graph="architecture"]');
  const toolbar = document.querySelector('[data-graph="architecture"] .ag-toolbar');
  if (!island || !toolbar) return null;
  const ir = island.getBoundingClientRect();
  const tr = toolbar.getBoundingClientRect();
  const toolbarButtons = Array.from(toolbar.querySelectorAll('button')).map((btn) => {
    const r = btn.getBoundingClientRect();
    return {
      control: btn.getAttribute('data-graph-control'),
      text: (btn.textContent || '').trim(),
      left: r.left,
      right: r.right,
      top: r.top,
      bottom: r.bottom,
    };
  });
  const nodes = Array.from(
    document.querySelectorAll('[data-graph="architecture"] .ag-design-module'),
  ).map((btn) => {
    const r = btn.getBoundingClientRect();
    const lines = Array.from(btn.children).map((ch) => ({
      cls: ch.className,
      text: (ch.textContent || '').trim(),
      clientH: ch.clientHeight,
      scrollH: ch.scrollHeight,
    }));
    return {
      id: btn.getAttribute('data-module-id'),
      left: r.left,
      right: r.right,
      top: r.top,
      bottom: r.bottom,
      clientH: btn.clientHeight,
      scrollH: btn.scrollHeight,
      lines,
    };
  });
  return {
    innerWidth: window.innerWidth,
    docScrollWidth: document.documentElement.scrollWidth,
    island: { left: ir.left, right: ir.right, top: ir.top, bottom: ir.bottom, width: ir.width },
    toolbar: { left: tr.left, right: tr.right, top: tr.top, bottom: tr.bottom },
    toolbarButtons,
    nodes,
  };
}"""


def _assert_graph_unclipped_and_fitted(page: Any, *, label: str) -> None:
    metrics = page.evaluate(_MEASURE_GRAPH_JS)
    assert metrics is not None, f"{label}: architecture graph or toolbar missing"
    assert metrics["docScrollWidth"] <= metrics["innerWidth"] + 1, (
        f"{label}: page overflowed horizontally "
        f"({metrics['docScrollWidth']} > {metrics['innerWidth']})"
    )

    island = metrics["island"]
    toolbar = metrics["toolbar"]
    assert toolbar["left"] >= island["left"] - 1, f"{label}: toolbar clipped on left"
    assert toolbar["right"] <= island["right"] + 1, f"{label}: toolbar clipped on right"
    assert toolbar["top"] >= island["top"] - 1, f"{label}: toolbar clipped on top"
    assert toolbar["bottom"] <= island["bottom"] + 1, f"{label}: toolbar clipped on bottom"
    reset_btn = next(
        (b for b in metrics["toolbarButtons"] if b["control"] == "reset"), None
    )
    assert reset_btn is not None and reset_btn["text"] == "100%"
    assert reset_btn["right"] <= island["right"] + 1, (
        f"{label}: 100% control clipped ({reset_btn['right']} > {island['right']})"
    )

    nodes = metrics["nodes"]
    assert nodes, f"{label}: no nodes rendered"
    min_left = min(node["left"] for node in nodes)
    max_right = max(node["right"] for node in nodes)
    left_gap = min_left - island["left"]
    right_gap = island["right"] - max_right
    assert abs(left_gap - right_gap) <= 6, (
        f"{label}: graph is not horizontally centered "
        f"(left_gap={left_gap:.1f}, right_gap={right_gap:.1f})"
    )
    for node in nodes:
        assert node["left"] >= island["left"] - 1, (
            f"{label}: node {node['id']} clipped on left ({node['left']} < {island['left']})"
        )
        assert node["right"] <= island["right"] + 1, (
            f"{label}: node {node['id']} clipped on right ({node['right']} > {island['right']})"
        )
        assert node["top"] >= island["top"] - 1, (
            f"{label}: node {node['id']} clipped on top ({node['top']} < {island['top']})"
        )
        assert node["bottom"] <= island["bottom"] + 1, (
            f"{label}: node {node['id']} clipped on bottom ({node['bottom']} > {island['bottom']})"
        )
        assert node["scrollH"] <= node["clientH"] + 1, (
            f"{label}: node {node['id']} card vertically clipped "
            f"(scrollH={node['scrollH']} > clientH={node['clientH']})"
        )
        for line in node["lines"]:
            assert line["scrollH"] <= line["clientH"] + 1, (
                f"{label}: node {node['id']} line {line['cls']} ({line['text']}) clipped "
                f"(scrollH={line['scrollH']} > clientH={line['clientH']})"
            )


@pytest.mark.parametrize(
    ("workflow", "viewport_width"),
    [
        ("spec_deliberate", 1440),
        ("spec_deliberate", 1280),
        ("spec_deliberate", 1024),
        ("deliberative_blueprint", 1440),
        ("full_sdlc_tdd", 1440),
    ],
)
def test_workflow_topology_nodes_and_toolbar_fit_without_clipping(
    graph_server: str,
    browser: Any,
    workflow: str,
    viewport_width: int,
) -> None:
    page = browser.new_page(viewport={"width": viewport_width, "height": 900})
    try:
        page.goto(f"{graph_server}/?run=run-{workflow}&lang=zh#design", wait_until="networkidle")
        page.wait_for_selector('[data-graph="architecture"][data-layout="elk"]', timeout=15_000)
        page.wait_for_timeout(200)
        _assert_graph_unclipped_and_fitted(page, label=f"{workflow}@{viewport_width}:initial")

        # Clicking "适应画布" keeps everything fitted and still responds to container resizes.
        page.locator('[data-graph="architecture"] [data-graph-control="fit"]').click()
        page.wait_for_timeout(150)
        _assert_graph_unclipped_and_fitted(page, label=f"{workflow}@{viewport_width}:after-fit")
    finally:
        page.close()


def test_spec_deliberate_survives_font_presets_and_dock_resize(
    graph_server: str,
    browser: Any,
) -> None:
    page = browser.new_page(viewport={"width": 1280, "height": 800})
    try:
        page.goto(
            f"{graph_server}/?run=run-spec_deliberate&lang=zh#design",
            wait_until="networkidle",
        )
        page.wait_for_selector('[data-graph="architecture"][data-layout="elk"]', timeout=15_000)
        page.wait_for_timeout(200)

        for preset in ("sm", "md", "lg", "xl"):
            page.evaluate(f"document.documentElement.setAttribute('data-font-size', '{preset}')")
            page.wait_for_timeout(120)
            _assert_graph_unclipped_and_fitted(page, label=f"spec_deliberate:font-{preset}")

        page.evaluate("document.documentElement.setAttribute('data-font-size', 'md')")
        page.locator('[data-graph="architecture"] [data-graph-control="fit"]').click()
        page.wait_for_timeout(120)
        dock_toggle = page.get_by_role("button", name="检查器")
        dock_toggle.first.click()
        page.wait_for_timeout(300)
        _assert_graph_unclipped_and_fitted(page, label="spec_deliberate:dock-open-after-fit")
    finally:
        page.close()

"""Release metadata, /healthz version alignment, and offline archive checks."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

from fastapi.testclient import TestClient

import olympus
from olympus.core.store import RunStore
from olympus.web.server import AriadneApp, create_fastapi_app

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_package_version_matches_pyproject_and_changelog() -> None:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project_version = pyproject["project"]["version"]
    assert project_version == "1.0.0"
    assert olympus.__version__ == project_version

    web_package = json.loads((REPO_ROOT / "web" / "package.json").read_text(encoding="utf-8"))
    assert web_package["version"] == project_version

    changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## [{project_version}]" in changelog


def test_healthz_and_openapi_report_package_version(tmp_path: Path) -> None:
    app = AriadneApp(store=RunStore(tmp_path / "healthz.db"), workspace_root=tmp_path)
    api = create_fastapi_app(app)
    client = TestClient(api)
    response = client.get("/healthz")
    assert response.status_code == 200
    payload = response.json()
    assert payload == {
        "ok": True,
        "service": "olympus-ariadne",
        "version": olympus.__version__,
    }
    assert api.openapi()["info"]["version"] == olympus.__version__


def test_release_archives_are_present_and_offline_self_contained() -> None:
    archives = [
        (
            REPO_ROOT / "docs" / "releases" / "v0.2.0",
            ["architecture-v02.html", "v01-to-v02-evolution.html"],
        ),
        (
            REPO_ROOT / "docs" / "releases" / "v0.3.0",
            ["architecture-v03.html", "v02-to-v03-evolution.html"],
        ),
        (
            REPO_ROOT / "docs" / "releases" / "v0.4.0",
            ["architecture-v04.html", "v03-to-v04-evolution.html"],
        ),
        (
            REPO_ROOT / "docs" / "releases" / "v0.5.0",
            ["architecture-v05.html", "v04-to-v05-evolution.html"],
        ),
        (
            REPO_ROOT / "docs" / "releases" / "v0.6.0",
            ["architecture-v06.html", "v05-to-v06-evolution.html"],
        ),
        (
            REPO_ROOT / "docs" / "releases" / "v0.7.0",
            ["architecture-v07.html", "v06-to-v07-evolution.html"],
        ),
        (
            REPO_ROOT / "docs" / "releases" / "v1.0.0",
            [],
        ),
    ]

    external_asset_re = re.compile(
        r"""<(?:script|link|img)\b[^>]*(?:src|href)\s*=\s*["']https?://""",
        re.IGNORECASE,
    )
    for release_dir, page_names in archives:
        readme = release_dir / "README.md"
        assert readme.is_file(), f"Missing release README: {readme}"
        for page_name in page_names:
            page = release_dir / page_name
            assert page.is_file(), f"Missing release visual archive: {page}"
            html = page.read_text(encoding="utf-8")
            assert "<!DOCTYPE html>" in html
            assert not external_asset_re.search(html), f"External CDN asset found in {page.name}"

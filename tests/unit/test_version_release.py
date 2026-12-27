"""Release metadata, /healthz version alignment, and offline archive checks."""

from __future__ import annotations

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
    assert project_version == "0.2.0"
    assert olympus.__version__ == project_version

    changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## [{project_version}]" in changelog


def test_healthz_reports_package_version(tmp_path: Path) -> None:
    app = AriadneApp(store=RunStore(tmp_path / "healthz.db"), workspace_root=tmp_path)
    client = TestClient(create_fastapi_app(app))
    response = client.get("/healthz")
    assert response.status_code == 200
    payload = response.json()
    assert payload == {
        "ok": True,
        "service": "olympus-ariadne",
        "version": olympus.__version__,
    }


def test_v020_release_archive_is_present_and_offline_self_contained() -> None:
    release_dir = REPO_ROOT / "docs" / "releases" / "v0.2.0"
    readme = release_dir / "README.md"
    html_pages = [
        release_dir / "architecture-v02.html",
        release_dir / "v01-to-v02-evolution.html",
    ]
    assert readme.is_file()

    external_asset_re = re.compile(
        r"""<(?:script|link|img)\b[^>]*(?:src|href)\s*=\s*["']https?://""",
        re.IGNORECASE,
    )
    for page in html_pages:
        assert page.is_file(), f"Missing release visual archive: {page}"
        html = page.read_text(encoding="utf-8")
        assert "<!DOCTYPE html>" in html
        assert not external_asset_re.search(html), f"External CDN asset found in {page.name}"

"""Unit and HTTP API tests for T3-style custom project icons, migration, and security."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from olympus.core.contracts import ProjectIconSpec, ProjectRecord
from olympus.core.global_store import GlobalStore
from olympus.core.store import RunStore
from olympus.web.project_icons import (
    MAX_PROJECT_ICON_BYTES,
    PROJECT_ICONS_DIRNAME,
    read_custom_project_icon,
    sanitize_svg_bytes,
)
from olympus.web.server import AriadneApp, create_fastapi_app

_VALID_PNG = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
    b"\x00\x00\x00\x0cIDATx\x9cc\x60\x00\x00\x00\x02\x00\x01\xe2!\xbc3"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)
_VALID_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
_VALID_WEBP = (
    b"RIFF\x1a\x00\x00\x00WEBPVP8 "
    b"\x0e\x00\x00\x00\x30\x01\x00\x9d\x01\x2a\x01\x00\x01\x00"
)
_VALID_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
    b'<defs><linearGradient id="g1"><stop offset="0%" stop-color="#2563eb"/>'
    b'<stop offset="100%" stop-color="#059669"/></linearGradient></defs>'
    b'<rect width="24" height="24" rx="6" fill="url(#g1)"/>'
    b'<path d="M6 12h12" stroke="#ffffff" stroke-width="2"/>'
    b"</svg>"
)


def _seed_project(
    tmp_path: Path, slug: str = "alpha-app", name: str = "Alpha App"
) -> tuple[Path, Path]:
    olympus_home = tmp_path / "home"
    olympus_home.mkdir(parents=True, exist_ok=True)
    proj_root = tmp_path / slug
    proj_root.mkdir(parents=True, exist_ok=True)
    state_dir = olympus_home / "projects" / slug / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    context_path = olympus_home / "projects" / slug / "context.md"
    context_path.write_text("# Alpha App\n", encoding="utf-8")

    gstore = GlobalStore(olympus_home / "global.db")
    gstore.create_project(
        ProjectRecord(
            slug=slug,
            name=name,
            root_path=str(proj_root.resolve()),
            state_dir=str(state_dir.resolve()),
            context_path=str(context_path.resolve()),
        )
    )
    return olympus_home, proj_root


def _make_client(tmp_path: Path, olympus_home: Path, proj_root: Path) -> TestClient:
    run_store = RunStore(tmp_path / "run.db")
    app = AriadneApp(
        store=run_store,
        workspace_root=proj_root,
        olympus_home=olympus_home,
    )
    return TestClient(create_fastapi_app(app))


def test_project_icon_spec_validation_rejects_illegal_shapes() -> None:
    assert ProjectIconSpec().kind == "default"
    preset = ProjectIconSpec(kind="preset", preset_name="rocket")
    assert preset.preset_color == "slate"

    with pytest.raises(ValidationError):
        ProjectIconSpec(kind="preset")  # missing preset_name

    with pytest.raises(ValidationError):
        ProjectIconSpec(kind="default", preset_name="rocket")

    with pytest.raises(ValidationError):
        ProjectIconSpec(kind="custom", filename="../escape.png")

    with pytest.raises(ValidationError):
        ProjectIconSpec(kind="custom", filename="bad.exe")


def test_legacy_projects_table_migrates_icon_json_idempotently(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_global.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE projects (
            project_id TEXT PRIMARY KEY,
            slug TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            root_path TEXT NOT NULL UNIQUE,
            state_dir TEXT NOT NULL UNIQUE,
            context_path TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            is_git_repo INTEGER NOT NULL DEFAULT 0,
            default_branch TEXT,
            default_workspace_mode TEXT NOT NULL DEFAULT 'brownfield',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        INSERT INTO projects (
            project_id, slug, name, root_path, state_dir, context_path,
            created_at, updated_at
        ) VALUES (
            'proj-legacy1', 'legacy-proj', 'Legacy Proj', '/tmp/legacy-proj',
            '/tmp/legacy-state', '/tmp/legacy-ctx.md',
            '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00'
        )
        """
    )
    conn.commit()
    conn.close()

    store = GlobalStore(db_path)
    # Re-instantiating verifies idempotent migration on already-migrated DB
    store = GlobalStore(db_path)

    loaded = store.find_project("legacy-proj")
    assert loaded is not None
    assert loaded.icon.kind == "default"

    updated = store.update_project_icon(
        loaded.project_id,
        ProjectIconSpec(kind="preset", preset_name="terminal", preset_color="emerald"),
    )
    assert updated.icon.kind == "preset"
    assert updated.icon.preset_name == "terminal"
    assert updated.icon.preset_color == "emerald"

    reloaded = store.find_project("legacy-proj")
    assert reloaded is not None
    assert reloaded.icon.preset_name == "terminal"
    assert reloaded.icon.preset_color == "emerald"


@pytest.mark.parametrize(
    "payload",
    [
        b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><foreignObject><div>x</div></foreignObject></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><iframe src="https://evil.test"/></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><object data="https://evil.test"/></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><embed src="https://evil.test"/></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)">'
        b'<rect width="10" height="10"/></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg">'
        b'<rect onclick="alert(1)" width="10" height="10"/></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink">'
        b'<use xlink:href="https://evil.test/x.svg#a"/></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><use href="javascript:alert(1)"/></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg">'
        b'<rect style="background:url(https://evil.test/a.png)"/></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg">'
        b'<rect style="background:\\75rl(https://evil.test/x)"/></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg">'
        b'<style>@/**/import "https://evil.test/x.css";</style></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg">'
        b'<style>@\\69mport "https://evil.test/x.css";</style></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg">'
        b'<style>rect { fill: /* unclosed comment</style></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg">'
        b'<style>@import url("https://evil.test/x.css");</style></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg">'
        b'<animateColor attributeName="fill" values="red;blue"/></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><discard begin="0s"/></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg">'
        b'<rect fill="data:image/svg+xml;base64,PHN2Zz4="/></svg>',
        b'<!DOCTYPE svg [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        b'<svg xmlns="http://www.w3.org/2000/svg"><text>&xxe;</text></svg>',
        b"<html><body>not an svg</body></html>",
    ],
)
def test_svg_sanitizer_rejects_xss_xxe_and_external_refs(payload: bytes) -> None:
    with pytest.raises(ValueError):
        sanitize_svg_bytes(payload)


def test_svg_sanitizer_accepts_safe_svg_with_local_gradient() -> None:
    clean = sanitize_svg_bytes(_VALID_SVG)
    assert b"<svg" in clean
    assert b"linearGradient" in clean
    assert b"<script" not in clean


def test_project_icon_http_lifecycle_preset_upload_serve_and_delete(tmp_path: Path) -> None:
    olympus_home, proj_root = _seed_project(tmp_path)
    client = _make_client(tmp_path, olympus_home, proj_root)

    # Default state
    listed = client.get("/api/zeus/projects")
    assert listed.status_code == 200
    proj = listed.json()["projects"][0]
    assert proj["icon"] == {
        "kind": "default",
        "preset_name": None,
        "preset_color": None,
        "custom_url": None,
    }
    assert client.get("/api/zeus/projects/alpha-app/icon").status_code == 404

    # Set preset icon
    res_preset = client.patch(
        "/api/zeus/projects/alpha-app/icon",
        json={"kind": "preset", "preset_name": "rocket", "preset_color": "amber"},
    )
    assert res_preset.status_code == 200
    assert res_preset.json()["project"]["icon"] == {
        "kind": "preset",
        "preset_name": "rocket",
        "preset_color": "amber",
        "custom_url": None,
    }

    # Upload PNG via multipart
    res_png = client.post(
        "/api/zeus/projects/alpha-app/icon/upload",
        files={"file": ("../../evil-name.png", _VALID_PNG, "image/png")},
    )
    assert res_png.status_code == 200
    png_icon = res_png.json()["project"]["icon"]
    assert png_icon["kind"] == "custom"
    assert png_icon["custom_url"].startswith("/api/zeus/projects/alpha-app/icon?v=")

    icons_dir = olympus_home / PROJECT_ICONS_DIRNAME
    png_files = list(icons_dir.glob("alpha-app-*.png"))
    assert len(png_files) == 1

    # Serve PNG and verify headers
    served_png = client.get(png_icon["custom_url"])
    assert served_png.status_code == 200
    assert served_png.headers["content-type"] == "image/png"
    assert served_png.headers["x-content-type-options"] == "nosniff"
    assert served_png.headers["cache-control"] == "private, max-age=300"
    assert served_png.content == _VALID_PNG

    # Upload JPEG and WebP magic checks
    res_jpg = client.post(
        "/api/zeus/projects/alpha-app/icon/upload",
        files={"file": ("photo.jpg", _VALID_JPEG, "image/jpeg")},
    )
    assert res_jpg.status_code == 200
    assert not png_files[0].exists()  # old file cleaned up

    res_webp = client.post(
        "/api/zeus/projects/alpha-app/icon/upload",
        files={"file": ("photo.webp", _VALID_WEBP, "image/webp")},
    )
    assert res_webp.status_code == 200

    # Upload valid SVG and verify sandbox CSP header
    res_svg = client.post(
        "/api/zeus/projects/alpha-app/icon/upload",
        files={"file": ("logo.svg", _VALID_SVG, "image/svg+xml")},
    )
    assert res_svg.status_code == 200
    svg_url = res_svg.json()["project"]["icon"]["custom_url"]
    served_svg = client.get(svg_url)
    assert served_svg.status_code == 200
    assert served_svg.headers["content-type"].startswith("image/svg+xml")
    assert served_svg.headers["x-content-type-options"] == "nosniff"
    assert (
        served_svg.headers["content-security-policy"]
        == "default-src 'none'; style-src 'unsafe-inline'; sandbox"
    )
    svg_files = list(icons_dir.glob("alpha-app-*.svg"))
    assert len(svg_files) == 1

    # Reject forged extension, malicious SVG, and oversized upload
    bad_ext = client.post(
        "/api/zeus/projects/alpha-app/icon/upload",
        files={"file": ("fake.png", b"definitely not a png", "image/png")},
    )
    assert bad_ext.status_code == 400

    bad_svg = client.post(
        "/api/zeus/projects/alpha-app/icon/upload",
        files={
            "file": (
                "xss.svg",
                b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
                "image/svg+xml",
            )
        },
    )
    assert bad_svg.status_code == 400

    oversized = client.post(
        "/api/zeus/projects/alpha-app/icon/upload",
        files={
            "file": (
                "big.png",
                _VALID_PNG + b"\x00" * (MAX_PROJECT_ICON_BYTES + 16),
                "image/png",
            )
        },
    )
    assert oversized.status_code == 413

    # Delete resets to default and deletes disk file
    res_del = client.delete("/api/zeus/projects/alpha-app/icon")
    assert res_del.status_code == 200
    assert res_del.json()["project"]["icon"]["kind"] == "default"
    assert not svg_files[0].exists()
    assert client.get("/api/zeus/projects/alpha-app/icon").status_code == 404


def test_project_icon_serving_blocks_path_traversal_and_symlinks(tmp_path: Path) -> None:
    olympus_home, proj_root = _seed_project(tmp_path)
    icons_dir = olympus_home / PROJECT_ICONS_DIRNAME
    icons_dir.mkdir(parents=True, exist_ok=True)
    secret = tmp_path / "secret.png"
    secret.write_bytes(_VALID_PNG)

    # Path traversal rejected directly
    with pytest.raises(FileNotFoundError):
        read_custom_project_icon(olympus_home, "../secret.png")

    # Symlink planted inside project-icons/ rejected on read and HTTP GET
    symlink_icon = icons_dir / "alpha-app-deadbeef1234.png"
    symlink_icon.symlink_to(secret)
    with pytest.raises(FileNotFoundError):
        read_custom_project_icon(olympus_home, symlink_icon.name)

    gstore = GlobalStore(olympus_home / "global.db")
    proj = gstore.find_project("alpha-app")
    assert proj is not None
    gstore.update_project_icon(
        proj.project_id,
        ProjectIconSpec(kind="custom", filename=symlink_icon.name, version="deadbeef1234"),
    )
    client = _make_client(tmp_path, olympus_home, proj_root)
    assert client.get("/api/zeus/projects/alpha-app/icon").status_code == 404


def test_svg_sanitizer_and_upload_reject_deep_nesting_and_excess_elements(
    tmp_path: Path,
) -> None:
    deep_svg = (
        b'<svg xmlns="http://www.w3.org/2000/svg">'
        + b"<g>" * 3000
        + b"</g>" * 3000
        + b"</svg>"
    )
    with pytest.raises(ValueError, match="depth"):
        sanitize_svg_bytes(deep_svg)

    huge_nodes_svg = (
        b'<svg xmlns="http://www.w3.org/2000/svg">'
        + b'<rect width="1" height="1"/>' * 5001
        + b"</svg>"
    )
    with pytest.raises(ValueError, match="element count"):
        sanitize_svg_bytes(huge_nodes_svg)

    olympus_home, proj_root = _seed_project(tmp_path)
    client = _make_client(tmp_path, olympus_home, proj_root)
    resp = client.post(
        "/api/zeus/projects/alpha-app/icon/upload",
        files={"file": ("deep.svg", deep_svg, "image/svg+xml")},
    )
    assert resp.status_code == 400


def test_custom_project_icon_filenames_are_isolated_across_colliding_slugs(
    tmp_path: Path,
) -> None:
    olympus_home, proj_root = _seed_project(tmp_path, slug="a.b", name="Project A.B")
    gstore = GlobalStore(olympus_home / "global.db")
    second_root = tmp_path / "a-b"
    second_root.mkdir(parents=True, exist_ok=True)
    second_state = olympus_home / "projects" / "a-b" / "state"
    second_state.mkdir(parents=True, exist_ok=True)
    second_ctx = olympus_home / "projects" / "a-b" / "context.md"
    second_ctx.write_text("# Project A-B\n", encoding="utf-8")
    gstore.create_project(
        ProjectRecord(
            slug="a-b",
            name="Project A-B",
            root_path=str(second_root.resolve()),
            state_dir=str(second_state.resolve()),
            context_path=str(second_ctx.resolve()),
        )
    )

    client = _make_client(tmp_path, olympus_home, proj_root)
    r1 = client.post(
        "/api/zeus/projects/a.b/icon/upload",
        files={"file": ("logo.png", _VALID_PNG, "image/png")},
    )
    r2 = client.post(
        "/api/zeus/projects/a-b/icon/upload",
        files={"file": ("logo.png", _VALID_PNG, "image/png")},
    )
    assert r1.status_code == 200
    assert r2.status_code == 200

    p1 = gstore.find_project("a.b")
    p2 = gstore.find_project("a-b")
    assert p1 is not None and p2 is not None
    assert p1.icon.filename is not None and p2.icon.filename is not None
    assert p1.icon.filename != p2.icon.filename

    # Resetting a.b must not delete a-b's icon file
    assert client.delete("/api/zeus/projects/a.b/icon").status_code == 200
    served = client.get("/api/zeus/projects/a-b/icon")
    assert served.status_code == 200
    assert served.content == _VALID_PNG

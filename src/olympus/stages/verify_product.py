"""Clean-directory product verification: boot the delivered product and probe it.

The product is materialized into a fresh sandbox from the workspace plus the run's
accepted overlay and deletions (rejecting any symlink escape), then booted in an
allowlisted environment with an isolated ``HOME`` against a brand-new empty data
directory so no host state or secrets can mask a broken delivery. Web apps must
serve ``GET /`` with an HTML ``Content-Type`` and real markup, HTTP APIs must
expose a non-HTML healthy endpoint, desktop apps must ship a real launchable GUI
surface (framework shell + HTML renderer, native GUI window entrypoint, or
runnable local HTML UI shell — never an in-memory stub), the listening socket
must belong to the booted process tree, and HTTP-backed surfaces must survive a
clean restart against the same data directory.
"""

from __future__ import annotations

import ast
import contextlib
import functools
import hashlib
import importlib.util
import json
import mimetypes
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, TextIO

from olympus.core.contracts import DeliverableKind, DesignSpec, GoalSpec, TaskPlan, new_id
from olympus.harness.delivery import _delivery_version, run_delivery_checks
from olympus.harness.verification_runner import BrowserJourney
from olympus.harness.worktree import (
    SandboxHandle,
    create_sandbox,
    load_accepted_deletions,
    remove_deleted_paths,
    remove_sandbox,
)
from olympus.stages.technology_stack import technology_stack_check

PRODUCT_VERIFIED_EVENT = "product.verified"

_HTTP_KINDS = frozenset({DeliverableKind.WEB_APP, DeliverableKind.REST_API})
_READINESS_PATHS: tuple[str, ...] = ("/", "/api/health", "/health")
_API_SURFACE_PATHS: tuple[str, ...] = ("/api/health", "/health", "/openapi.json", "/api", "/")
_HEALTH_PATHS = frozenset({"/api/health", "/health"})
_ASGI_APP_RE = re.compile(
    r"(?m)^\s*([A-Za-z_]\w*)\s*=\s*(?:FastAPI|Starlette|Quart|Litestar|Sanic)\("
)
_HTML_MEDIA_TYPES = frozenset({"text/html"})
_HTML_MARKERS: tuple[str, ...] = (
    "<!doctype",
    "<html",
    "<head",
    "<body",
    "<main",
    "<div",
    "<h1",
    "<form",
    "<section",
    "<script",
)
_ROUTE_HINT_RE = re.compile(r"\b(GET|POST)\s+(/[A-Za-z0-9_./{}:-]+)")
_PERSISTENCE_HINT_RE = re.compile(
    r"persist|survive|restart|sqlite|database|持久化|重启|不丢失|数据库",
    re.IGNORECASE,
)
_ENV_ALLOWLIST: tuple[str, ...] = (
    "PATH",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TERM",
    "TZ",
    "NODE_PATH",
    "UV_CACHE_DIR",
    "PLAYWRIGHT_BROWSERS_PATH",
    "SYSTEMROOT",
)
_IGNORED_DATA_SUBDIRS = frozenset({"tmp", "home"})
_MAX_WEB_ASSETS = 30
_DISCOVERY_IGNORED_DIRS = frozenset({
    ".git", ".hg", ".svn", ".olympus", ".venv", "venv", "env", "node_modules", "__pycache__",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", "tests", "test", "__tests__", "spec",
    "specs", "fixtures", "mocks", "__mocks__", "e2e", "playwright-report", "test-results",
    "target", "coverage", ".gradle",
})
_DISCOVERY_MAX_DEPTH = 3
_DISCOVERY_MAX_FILES = 1_000
_DISCOVERY_STEM_PRIORITY: dict[str, int] = {
    "server": 0, "main": 1, "app": 2, "start": 3, "run": 4, "index": 5,
}
_LEGACY_ROOT_NODE_ENTRIES = frozenset({"server.js", "app.js", "index.js"})
_ROOT_NODE_ENTRIES: tuple[str, ...] = (
    "server.js", "app.js", "index.js", "server.mjs", "app.mjs", "index.mjs",
    "main.js", "main.mjs", "server.ts", "app.ts", "index.ts", "main.ts",
    "server.mts", "app.mts", "index.mts", "main.mts",
)
_NODE_TS_EXTS = frozenset({".ts", ".mts"})
_NODE_ENTRY_EXTS = frozenset({".js", ".mjs", ".cjs", ".ts", ".mts"})
_JS_COMMENT_OR_STRING_RE = re.compile(
    r'("(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|`(?:\\.|[^`\\])*`)|//[^\n]*|/\*[\s\S]*?\*/'
)
_NODE_SERVER_SIGNAL_RE = re.compile(r"(?:\.\s*listen|\b(?:Bun|Deno)\.serve)\s*\(")
_NODE_ELECTRON_IMPORT_RE = re.compile(
    r"""\brequire\s*\(\s*['"]electron['"]\s*\)|\bfrom\s+['"]electron['"]"""
)
_NODE_MAIN_GUARD_RE = re.compile(r"\b(?:process\.argv|isMain|require\.main)\b|\.\s*listen\s*\(")
_PYTHON_SERVER_SIGNAL_RE = re.compile(
    r"\b(?:HTTPServer|ThreadingHTTPServer|Flask|make_server|serve_forever|uvicorn\.run|app\.run)\b"
)
_PYTHON_MAIN_GUARD_RE = re.compile(
    r"""if\s+__name__\s*==\s*['"]__main__['"]|serve_forever|uvicorn\.run"""
)
_DESKTOP_DOC_DIRS = frozenset({
    "docs", "doc", "documentation", "examples", "example", "demo", "demos",
    "reports", "site", "storybook-static",
})
_DESKTOP_FRONTEND_DIRS = frozenset({
    "dist", "build", "out", "public", "ui", "web", "frontend", "renderer",
    "app", "src", "www", "resources", "static",
})
_MAX_DESKTOP_SCAN_FILES = 2_000
_MAX_STATIC_SERVE_BYTES = 5 * 1024 * 1024
_DESKTOP_HTML_EXTS = frozenset({".html", ".htm"})
_DESKTOP_JS_EXTS = frozenset({".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".jsx", ".tsx"})
_DESKTOP_FRAMEWORK_START_RE = re.compile(
    r"\b(?:electron|electron-forge|tauri|wails|neutralino|neu)\b", re.IGNORECASE
)
_ELECTRON_SCRIPT_RE = re.compile(r"\belectron\b", re.IGNORECASE)
_ELECTRON_WINDOW_RE = re.compile(r"\b(?:BrowserWindow|WebContentsView|BrowserView)\b")
_ELECTRON_LOAD_RE = re.compile(r"\.\s*(?:loadFile|loadURL)\s*\(")
_ELECTRON_LOAD_FILE_RE = re.compile(r"\.\s*loadFile\s*\(")
_ELECTRON_LOAD_URL_RE = re.compile(r"\.\s*loadURL\s*\(")
_JS_STRING_LITERAL_RE = re.compile(
    r"""^(?:"((?:\\.|[^"\\])*)"|'((?:\\.|[^'\\])*)'|`((?:\\.|[^`\\$]|\$(?!\{))*)`)$"""
)
_JS_PATH_JOIN_RE = re.compile(
    r"^(?:(?:path|node_path)\s*\.\s*)?(?:join|resolve)\s*\((.*)\)$", re.DOTALL
)
_JS_DIRNAME_TEMPLATE_RE = re.compile(
    r"^`\$\{\s*(?:__dirname|import\.meta\.dirname)\s*\}/([^`$]+)`$"
)
_JS_IDENT_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")
_JS_CONST_BINDING_RE = re.compile(r"\b(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*")
_HTTP_URL_RE = re.compile(r"^https?://", re.IGNORECASE)
_QT_PY_CALLS = frozenset({
    "QApplication", "QGuiApplication", "QMainWindow", "QWidget", "QDialog",
    "QQuickView", "QQmlApplicationEngine",
})
_QT_PY_BASES = frozenset({"QMainWindow", "QWidget", "QDialog"})
_PYTHON_GUI_TOOLKITS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "tkinter": (frozenset({"Tk", "Toplevel", "mainloop"}), frozenset({"Tk", "Toplevel", "Frame"})),
    "customtkinter": (
        frozenset({"CTk", "CTkToplevel", "mainloop"}),
        frozenset({"CTk", "CTkToplevel", "CTkFrame"}),
    ),
    "PySide6": (_QT_PY_CALLS, _QT_PY_BASES),
    "PySide2": (_QT_PY_CALLS, _QT_PY_BASES),
    "PyQt6": (_QT_PY_CALLS, _QT_PY_BASES),
    "PyQt5": (_QT_PY_CALLS, _QT_PY_BASES),
    "wx": (
        frozenset({"App", "Frame", "Dialog", "MainLoop"}),
        frozenset({"App", "Frame", "Dialog"}),
    ),
    "kivy": (frozenset({"App", "Window", "run"}), frozenset({"App", "Widget", "Screen"})),
    "flet": (frozenset({"app", "run"}), frozenset({"UserControl", "Control"})),
    "webview": (frozenset({"create_window", "start"}), frozenset()),
}
_GTK_PY_CALLS = frozenset({"Application", "Window", "ApplicationWindow", "Builder", "main"})
_GTK_PY_BASES = frozenset({"Application", "Window", "ApplicationWindow"})
_RUST_GUI_CRATES_RE = re.compile(r"(?m)^\s*(eframe|egui|iced|slint|gtk4|fltk|druid)\s*=")
_RUST_GUI_ENTRY_RE = re.compile(
    r"\b(?:eframe::run_native|run_native|iced::run|iced::application|"
    r"Application::builder|Application::new|slint::include_modules!)\b"
)
_DOTNET_GUI_CSPROJ_RE = re.compile(
    r"<UseWPF>\s*true\s*</UseWPF>|<UseWindowsForms>\s*true\s*</UseWindowsForms>|"
    r"<UseMaui>\s*true\s*</UseMaui>|Avalonia",
    re.IGNORECASE,
)
_DOTNET_GUI_ENTRY_RE = re.compile(
    r"\b(?:Application\.Run|StartWithClassicDesktopLifetime|InitializeComponent|"
    r"Window|MainWindow|Form)\b"
)
_NATIVE_SOURCE_PATTERNS: tuple[tuple[str, str, re.Pattern[str], re.Pattern[str], bool], ...] = (
    (
        "jvm",
        "jvm-gui",
        re.compile(r"\bimport\s+(?:javax\.swing|javafx\.application|javafx\.stage|org\.eclipse\.swt)\b"),
        re.compile(r"\b(?:JFrame|JDialog|SwingUtilities|Application\.launch|Stage|Display|Shell)\b"),
        True,
    ),
    (
        "swift",
        "swift-gui",
        re.compile(r"(?m)^\s*import\s+(?:SwiftUI|AppKit)\b"),
        re.compile(r"\b(?:WindowGroup|NSWindow|NSApplication)\b"),
        True,
    ),
    (
        "cpp",
        "cpp-gui",
        re.compile(
            r'#\s*include\s*[<"](?:QApplication|QMainWindow|QWidget|QtWidgets|'
            r'gtk/gtk\.h|gtkmm\.h|windows\.h)[>"]'
        ),
        re.compile(
            r"\b(?:QApplication|QMainWindow|gtk_application_new|CreateWindowEx|CreateWindow)\b"
        ),
        False,
    ),
)


@dataclass(frozen=True)
class ProductVerificationResult:
    passed: bool
    summary: str
    failures: tuple[str, ...]
    report_path: str | None
    boot_log_path: str | None
    screenshot_path: str | None
    checks: list[dict[str, Any]] = field(default_factory=list)
    screenshot_sha256: str | None = None
    evidence_hashes: dict[str, str] = field(default_factory=dict)
    browser_suite_sha256: str | None = None

    def as_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "passed": self.passed,
            "summary": self.summary,
            "failures": list(self.failures),
            "report_path": self.report_path,
            "boot_log_path": self.boot_log_path,
            "screenshot_path": self.screenshot_path,
            "checks": self.checks,
        }
        if self.screenshot_sha256 is not None:
            payload["screenshot_sha256"] = self.screenshot_sha256
        if self.evidence_hashes:
            payload["evidence_hashes"] = self.evidence_hashes
        if self.browser_suite_sha256:
            payload["browser_suite_sha256"] = self.browser_suite_sha256
        return payload


@dataclass(frozen=True)
class _ServerCommand:
    argv: tuple[str, ...]
    label: str


@dataclass(frozen=True)
class _PersistenceProbe:
    path: str
    marker: str


@dataclass(frozen=True)
class _BootOutcome:
    port: int
    url: str
    ready: bool
    surface_ok: bool
    checks: list[dict[str, Any]]
    failures: list[str]
    screenshot_path: str | None = None
    persistence_probe: _PersistenceProbe | None = None
    persistence_outcome: str = "none"
    persistence_detail: str = ""


@dataclass(frozen=True)
class _DesktopSurface:
    framework: str
    entrypoint_label: str
    detail: str
    renderer_html: Path | None = None
    requires_http_boot: bool = False


@dataclass(frozen=True)
class _DesktopScanResult:
    surface: _DesktopSurface | None
    diagnostics: tuple[str, ...] = ()


def _strip_c_comments(source: str, *, blank_strings: bool = False) -> str:
    def _replace(match: re.Match[str]) -> str:
        quoted = match.group(1)
        if quoted is None:
            return " "
        return '""' if blank_strings else quoted

    return _JS_COMMENT_OR_STRING_RE.sub(_replace, source)


def _is_real_html_file(path: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    body = _read_text(path, max_bytes=8_192)
    if not body.strip():
        return False
    lowered = body[:4_000].lower()
    return any(marker in lowered for marker in _HTML_MARKERS)


def _safe_resolve_under(root: Path, rel_path: str) -> Path | None:
    rel = Path(rel_path)
    if rel.is_absolute() or ".." in rel.parts:
        return None
    root_resolved = root.resolve()
    cursor = root_resolved
    for part in rel.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            return None
    resolved = cursor.resolve()
    if resolved != root_resolved and root_resolved not in resolved.parents:
        return None
    return resolved


def _resolve_confined_path(
    base_dir: Path,
    boundary_root: Path,
    raw_rel: str,
    *,
    allow_leading_slash: bool = False,
) -> Path | None:
    """Resolve ``raw_rel`` from ``base_dir`` without escaping ``boundary_root`` or symlinks."""
    cleaned = raw_rel.strip().replace("\\", "/")
    if not cleaned or "\x00" in cleaned:
        return None
    root_resolved = boundary_root.resolve()
    cursor = base_dir.resolve()
    if cursor != root_resolved and root_resolved not in cursor.parents:
        return None
    if allow_leading_slash:
        cleaned = cleaned.lstrip("/")
        if not cleaned:
            return cursor
    if cleaned.startswith("/") or re.match(r"^[A-Za-z]:", cleaned):
        return None
    for part in Path(cleaned).parts:
        if part in ("", "."):
            continue
        if part == "..":
            if cursor == root_resolved:
                return None
            cursor = cursor.parent
            continue
        candidate = cursor / part
        if candidate.is_symlink():
            return None
        cursor = candidate
    resolved = cursor.resolve()
    if resolved != root_resolved and root_resolved not in resolved.parents:
        return None
    return resolved


def _is_under_dir(path: Path, parent_dir: Path) -> bool:
    try:
        path.relative_to(parent_dir)
    except ValueError:
        return False
    return True


def _has_doc_ancestor(path: Path, base_dir: Path) -> bool:
    try:
        rel_parts = path.relative_to(base_dir).parts[:-1]
    except ValueError:
        return True
    return any(part.lower() in _DESKTOP_DOC_DIRS for part in rel_parts)


def _find_html_in_dir(
    target_dir: Path, html_files: list[Path], *, allow_doc_subdirs: bool = False
) -> Path | None:
    if not target_dir.is_dir() or target_dir.is_symlink():
        return None
    for idx_name in ("index.html", "index.htm"):
        direct = target_dir / idx_name
        if _is_real_html_file(direct):
            return direct
    matches = [
        h for h in html_files
        if _is_under_dir(h, target_dir)
        and (allow_doc_subdirs or not _has_doc_ancestor(h, target_dir))
    ]
    return _pick_best_html(matches, target_dir)


def _extract_first_call_arg(code: str, start_idx: int) -> str | None:
    depth = 0
    quote: str | None = None
    escaped = False
    for idx in range(start_idx, len(code)):
        ch = code[idx]
        if quote is not None:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
            continue
        if ch in ('"', "'", "`"):
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            if depth == 0:
                return code[start_idx:idx].strip() if ch == ")" else None
            depth -= 1
        elif ch == "," and depth == 0:
            return code[start_idx:idx].strip()
    return None


def _split_top_level_args(expr: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    quote: str | None = None
    escaped = False
    start = 0
    for idx, ch in enumerate(expr):
        if quote is not None:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
            continue
        if ch in ('"', "'", "`"):
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            parts.append(expr[start:idx].strip())
            start = idx + 1
    tail = expr[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def _unquote_js_literal(expr: str) -> str | None:
    match = _JS_STRING_LITERAL_RE.match(expr.strip())
    if match is None:
        return None
    raw = next((g for g in match.groups() if g is not None), None)
    if raw is None:
        return None
    return (
        raw.replace("\\\\", "\\")
        .replace("\\/", "/")
        .replace('\\"', '"')
        .replace("\\'", "'")
    )


def _extract_js_const_bindings(code: str) -> dict[str, str]:
    bindings: dict[str, str] = {}
    for match in _JS_CONST_BINDING_RE.finditer(code):
        name = match.group(1)
        idx = match.end()
        depth = 0
        quote: str | None = None
        escaped = False
        end = len(code)
        for pos in range(idx, len(code)):
            ch = code[pos]
            if quote is not None:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == quote:
                    quote = None
                continue
            if ch in ('"', "'", "`"):
                quote = ch
            elif ch in "([{":
                depth += 1
            elif ch in ")]}":
                if depth == 0:
                    end = pos
                    break
                depth -= 1
            elif ch in ";\n" and depth == 0:
                end = pos
                break
        rhs = code[idx:end].strip()
        if rhs and name not in bindings:
            bindings[name] = rhs
    return bindings


def _strip_url_suffix(raw: str) -> str:
    return raw.split("#", 1)[0].split("?", 1)[0].strip()


def _resolve_js_path_expr(
    expr: str,
    *,
    script_dir: Path,
    pkg_dir: Path,
    ws_root: Path,
    bindings: dict[str, str],
    _depth: int = 0,
) -> tuple[bool, list[Path], str]:
    cleaned = expr.strip()
    if not cleaned or _depth > 3:
        return False, [], ""
    lit = _unquote_js_literal(cleaned)
    if lit is not None:
        rel = _strip_url_suffix(lit)
        if not rel:
            return True, [], lit
        candidates: list[Path] = []
        for base in (script_dir, pkg_dir):
            resolved = _resolve_confined_path(base, ws_root, rel)
            if resolved is not None and resolved not in candidates:
                candidates.append(resolved)
        return True, candidates, lit
    tpl = _JS_DIRNAME_TEMPLATE_RE.match(cleaned)
    if tpl is not None:
        rel = _strip_url_suffix(tpl.group(1))
        resolved = _resolve_confined_path(script_dir, ws_root, rel) if rel else None
        return True, ([resolved] if resolved is not None else []), rel
    join_match = _JS_PATH_JOIN_RE.match(cleaned)
    if join_match is not None:
        args = _split_top_level_args(join_match.group(1))
        if not args:
            return False, [], ""
        if args[0] in {"__dirname", "import.meta.dirname"}:
            base_dirs: tuple[Path, ...] = (script_dir,)
            seg_args = args[1:]
        elif args[0] in {"process.cwd()", "app.getAppPath()"}:
            base_dirs = (pkg_dir,)
            seg_args = args[1:]
        else:
            base_dirs = (script_dir, pkg_dir)
            seg_args = args
        segments: list[str] = []
        for arg in seg_args:
            val = _unquote_js_literal(arg)
            if val is None:
                return False, [], ""
            segments.append(val)
        joined = _strip_url_suffix("/".join(segments))
        if not joined:
            return False, [], ""
        candidates = []
        for base in base_dirs:
            resolved = _resolve_confined_path(base, ws_root, joined)
            if resolved is not None and resolved not in candidates:
                candidates.append(resolved)
        return True, candidates, joined
    if _JS_IDENT_RE.match(cleaned) and cleaned in bindings:
        return _resolve_js_path_expr(
            bindings[cleaned],
            script_dir=script_dir,
            pkg_dir=pkg_dir,
            ws_root=ws_root,
            bindings=bindings,
            _depth=_depth + 1,
        )
    return False, [], ""


def _resolve_electron_renderer(
    *,
    pkg_scripts: list[Path],
    pkg_dir: Path,
    rel_pkg: str,
    ws_root: Path,
    html_files: list[Path],
) -> tuple[Path | None, bool, bool, list[str]]:
    """Inspect Electron scripts to resolve actual ``loadFile(...)`` HTML targets."""
    has_load_file = False
    has_load_url = False
    has_dynamic_load_file = False
    matched_htmls: list[Path] = []
    missing_targets: list[str] = []
    for script_path in pkg_scripts:
        raw = _read_text(script_path)
        blanked = _strip_c_comments(raw, blank_strings=True)
        if _ELECTRON_LOAD_URL_RE.search(blanked):
            has_load_url = True
        if not _ELECTRON_LOAD_FILE_RE.search(blanked):
            continue
        code = _strip_c_comments(raw, blank_strings=False)
        bindings = _extract_js_const_bindings(code)
        for match in _ELECTRON_LOAD_FILE_RE.finditer(code):
            has_load_file = True
            arg_expr = _extract_first_call_arg(code, match.end())
            if not arg_expr:
                has_dynamic_load_file = True
                continue
            is_static, candidates, display_target = _resolve_js_path_expr(
                arg_expr,
                script_dir=script_path.parent,
                pkg_dir=pkg_dir,
                ws_root=ws_root,
                bindings=bindings,
            )
            if not is_static:
                has_dynamic_load_file = True
                continue
            hit = next((cand for cand in candidates if _is_real_html_file(cand)), None)
            if hit is not None:
                matched_htmls.append(hit)
            elif display_target not in missing_targets:
                missing_targets.append(display_target or arg_expr)
    if matched_htmls:
        return _pick_best_html(matched_htmls, pkg_dir), has_load_file, has_load_url, []
    if missing_targets and not has_dynamic_load_file:
        joined = ", ".join(repr(t) for t in missing_targets[:3])
        return (
            None,
            has_load_file,
            has_load_url,
            [
                f"Electron package {rel_pkg} calls loadFile({joined}), "
                "but no real HTML renderer (.html) exists at the declared target"
            ],
        )
    if has_dynamic_load_file:
        scoped = [
            h for h in html_files
            if _is_under_dir(h, pkg_dir) and not _has_doc_ancestor(h, pkg_dir)
        ]
        if scoped:
            return _pick_best_html(scoped, pkg_dir), has_load_file, has_load_url, []
        rel_pkg_dir = pkg_dir.relative_to(ws_root).as_posix() or "."
        return (
            None,
            has_load_file,
            has_load_url,
            [
                f"Electron package {rel_pkg} calls loadFile() without any real "
                f"HTML renderer (.html) inside {rel_pkg_dir}"
            ],
        )
    return None, has_load_file, has_load_url, []


def _resolve_web_shell_renderer(
    fw_name: str,
    cfg_path: Path,
    cfg_data: dict[str, Any],
    ws_root: Path,
    html_files: list[Path],
) -> tuple[Path | None, bool, str | None]:
    """Validate that a Tauri/Wails/Neutralino config points to a real HTML renderer."""
    rel_cfg = cfg_path.relative_to(ws_root).as_posix()
    cfg_dir = cfg_path.parent
    if fw_name == "tauri":
        build = cfg_data.get("build")
        build_dict = build if isinstance(build, dict) else {}
        dist_key: str | None = None
        raw_dist: str | list[str] | None = None
        for key in ("frontendDist", "distDir"):
            val = build_dict.get(key)
            if isinstance(val, str) and val.strip():
                dist_key, raw_dist = key, val.strip()
                break
            if isinstance(val, list):
                items = [v.strip() for v in val if isinstance(v, str) and v.strip()]
                if items:
                    dist_key, raw_dist = key, items
                    break
        if dist_key is not None and raw_dist is not None:
            entries = [raw_dist] if isinstance(raw_dist, str) else list(raw_dist)
            has_http_dist = False
            for entry in entries:
                if _HTTP_URL_RE.match(entry):
                    has_http_dist = True
                    continue
                target = _resolve_confined_path(cfg_dir, ws_root, entry)
                if target is None:
                    continue
                if _is_real_html_file(target):
                    return target, False, None
                found = _find_html_in_dir(target, html_files)
                if found is not None:
                    return found, False, None
            if has_http_dist:
                return None, True, None
            return (
                None,
                False,
                f"tauri config {rel_cfg} declares build.{dist_key}={raw_dist!r}, "
                "but no real HTML renderer (.html) exists there",
            )
        project_root = (
            cfg_dir.parent if cfg_dir.name == "src-tauri" and cfg_dir != ws_root else cfg_dir
        )
        direct_candidates = [
            h for h in html_files
            if h.parent == project_root
            or (
                _is_under_dir(h, project_root)
                and not _has_doc_ancestor(h, project_root)
                and h.relative_to(project_root).parts[0].lower() in _DESKTOP_FRONTEND_DIRS
            )
        ]
        found = _pick_best_html(direct_candidates, project_root)
        if found is not None:
            return found, False, None
        for dev_key in ("devUrl", "devPath"):
            dev_val = build_dict.get(dev_key)
            if isinstance(dev_val, str) and _HTTP_URL_RE.match(dev_val.strip()):
                return None, True, None
        return (
            None,
            False,
            f"tauri config {rel_cfg} found without a configured frontendDist/distDir "
            "or a real HTML renderer (.html) in the Tauri project root",
        )

    if fw_name == "wails":
        for key in ("assetdir", "frontend:dir"):
            raw_val = cfg_data.get(key)
            if isinstance(raw_val, str) and raw_val.strip():
                target = _resolve_confined_path(cfg_dir, ws_root, raw_val.strip())
                if target is not None:
                    if _is_real_html_file(target):
                        return target, False, None
                    if key == "frontend:dir":
                        dist_found = _find_html_in_dir(target / "dist", html_files)
                        if dist_found is not None:
                            return dist_found, False, None
                    found = _find_html_in_dir(target, html_files)
                    if found is not None:
                        return found, False, None
                return (
                    None,
                    False,
                    f"wails config {rel_cfg} declares {key}={raw_val.strip()!r}, "
                    "but no real HTML renderer (.html) exists there",
                )
        default_fe = cfg_dir / "frontend"
        for candidate_dir in (default_fe / "dist", default_fe):
            found = _find_html_in_dir(candidate_dir, html_files)
            if found is not None:
                return found, False, None
        return (
            None,
            False,
            f"wails config {rel_cfg} found without any real HTML renderer (.html) "
            "under its frontend directory",
        )

    raw_doc_root = cfg_data.get("documentRoot")
    raw_url = cfg_data.get("url")
    if isinstance(raw_url, str) and _HTTP_URL_RE.match(raw_url.strip()):
        return None, True, None
    doc_root: Path | None = None
    if isinstance(raw_doc_root, str) and raw_doc_root.strip():
        doc_root = _resolve_confined_path(
            cfg_dir, ws_root, raw_doc_root.strip(), allow_leading_slash=True
        )
        if doc_root is None or not doc_root.is_dir():
            return (
                None,
                False,
                f"neutralino config {rel_cfg} declares documentRoot={raw_doc_root.strip()!r}, "
                "but that directory does not exist",
            )
    if isinstance(raw_url, str) and raw_url.strip():
        clean_url = _strip_url_suffix(raw_url.strip())
        if clean_url in ("", "/"):
            search_dir = doc_root or cfg_dir
            for idx_name in ("index.html", "index.htm"):
                direct = search_dir / idx_name
                if _is_real_html_file(direct):
                    return direct, False, None
            if doc_root is not None and doc_root != cfg_dir:
                found = _find_html_in_dir(doc_root, html_files)
                if found is not None:
                    return found, False, None
        else:
            bases = (doc_root, cfg_dir) if doc_root is not None else (cfg_dir,)
            for base in bases:
                target = _resolve_confined_path(
                    base, ws_root, clean_url, allow_leading_slash=True
                )
                if target is None:
                    continue
                if _is_real_html_file(target):
                    return target, False, None
                found = _find_html_in_dir(target, html_files)
                if found is not None:
                    return found, False, None
        return (
            None,
            False,
            f"neutralino config {rel_cfg} declares url={raw_url.strip()!r}, "
            "but no real HTML renderer (.html) exists at the configured target",
        )
    search_dir = doc_root if doc_root is not None else (cfg_dir / "resources")
    found = _find_html_in_dir(search_dir, html_files)
    if found is not None:
        return found, False, None
    return (
        None,
        False,
        f"neutralino config {rel_cfg} found without any real HTML renderer (.html) "
        "in its configured documentRoot/resources",
    )


def _pick_best_html(candidates: list[Path], preferred_dir: Path | None) -> Path | None:
    if not candidates:
        return None

    def _rank(path: Path) -> tuple[int, int, int, str]:
        in_preferred = 0
        if preferred_dir is not None:
            try:
                path.relative_to(preferred_dir)
                in_preferred = 0
            except ValueError:
                in_preferred = 1
        is_index = 0 if path.name.lower() == "index.html" else 1
        return (in_preferred, is_index, len(path.parts), path.as_posix())

    return min(candidates, key=_rank)


def _inspect_python_gui_file(path: Path, rel: str) -> tuple[str | None, str | None]:
    """Verify via AST that ``path`` parses cleanly and constructs a native Python GUI."""
    source = _read_text(path)
    if not source.strip():
        return None, None
    try:
        tree = ast.parse(source, filename=rel)
    except SyntaxError as exc:
        if any(mod in source for mod in (*_PYTHON_GUI_TOOLKITS, "gi.repository")):
            return None, f"Python desktop GUI candidate {rel} has a SyntaxError ({exc.msg})"
        return None, None
    imported_toolkits: set[str] = set()
    imported_gtk = False
    call_names: set[str] = set()
    base_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = alias.name.split(".", 1)[0]
                if root_mod in _PYTHON_GUI_TOOLKITS:
                    imported_toolkits.add(root_mod)
        elif isinstance(node, ast.ImportFrom) and node.module:
            root_mod = node.module.split(".", 1)[0]
            if root_mod in _PYTHON_GUI_TOOLKITS:
                imported_toolkits.add(root_mod)
            if node.module == "gi.repository" and any(
                a.name in {"Gtk", "Adw"} for a in node.names
            ):
                imported_gtk = True
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                call_names.add(node.func.id)
            elif isinstance(node.func, ast.Attribute):
                call_names.add(node.func.attr)
        elif isinstance(node, ast.ClassDef):
            for base in node.bases:
                name = (
                    base.id if isinstance(base, ast.Name)
                    else base.attr if isinstance(base, ast.Attribute) else None
                )
                if name:
                    base_names.add(name)
    for toolkit in sorted(imported_toolkits):
        expected_calls, expected_bases = _PYTHON_GUI_TOOLKITS[toolkit]
        if (call_names & expected_calls) or (base_names & expected_bases):
            return toolkit, None
    if imported_gtk and ((call_names & _GTK_PY_CALLS) or (base_names & _GTK_PY_BASES)):
        return "gtk", None
    return None, None


def _is_electron_package(data: dict[str, Any]) -> bool:
    for dep_key in ("dependencies", "devDependencies", "optionalDependencies"):
        deps = data.get(dep_key)
        if isinstance(deps, dict) and "electron" in deps:
            return True
    scripts = data.get("scripts")
    if isinstance(scripts, dict):
        for val in scripts.values():
            if isinstance(val, str) and _ELECTRON_SCRIPT_RE.search(val):
                return True
    return False


def _is_desktop_framework_start_script(workspace: Path) -> bool:
    package_json = workspace / "package.json"
    if not package_json.is_file() or package_json.is_symlink():
        return False
    start = _package_start_script(package_json)
    return bool(start and _DESKTOP_FRAMEWORK_START_RE.search(start))


def _discover_desktop_surface(workspace: Path) -> _DesktopScanResult:
    """Deterministically inspect a clean workspace for a real desktop GUI deliverable."""
    ws_root = workspace.resolve()
    buckets: dict[str, list[Path]] = {
        k: [] for k in (
            "html", "pkg", "tauri", "wails", "neutralino", "js", "py",
            "cargo", "rs", "jvm", "csproj", "dotnet", "swift", "cpp",
        )
    }
    manifests = {
        "package.json": "pkg", "tauri.conf.json": "tauri", "wails.json": "wails",
        "neutralino.config.json": "neutralino", "cargo.toml": "cargo",
    }
    exts = {
        ".py": "py", ".pyw": "py", ".rs": "rs", ".java": "jvm", ".kt": "jvm",
        ".cs": "dotnet", ".xaml": "dotnet", ".swift": "swift", ".csproj": "csproj",
        ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp", ".c": "cpp",
    }
    scanned = 0
    for dirpath, dirnames, filenames in os.walk(ws_root, followlinks=False):
        current = Path(dirpath)
        dirnames[:] = sorted(
            n for n in dirnames
            if n not in _DISCOVERY_IGNORED_DIRS and not (current / n).is_symlink()
        )
        for filename in sorted(filenames):
            if scanned >= _MAX_DESKTOP_SCAN_FILES:
                break
            path = current / filename
            if path.is_symlink():
                continue
            scanned += 1
            lower, suffix = filename.lower(), path.suffix.lower()
            if suffix in _DESKTOP_HTML_EXTS and _is_real_html_file(path):
                buckets["html"].append(path)
            elif lower in manifests:
                buckets[manifests[lower]].append(path)
            if suffix in _DESKTOP_JS_EXTS:
                buckets["js"].append(path)
            elif suffix in exts:
                buckets[exts[suffix]].append(path)
        if scanned >= _MAX_DESKTOP_SCAN_FILES:
            break

    html_files, diagnostics = buckets["html"], []

    # 1. Electron desktop apps
    for pkg_path in buckets["pkg"]:
        rel_pkg = pkg_path.relative_to(ws_root).as_posix()
        try:
            data = json.loads(_read_text(pkg_path))
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict) or not _is_electron_package(data):
            continue
        pkg_dir = pkg_path.parent
        main_field, main_path = data.get("main"), None
        if isinstance(main_field, str) and main_field.strip():
            raw_main = main_field.strip()
            main_path = next(
                (c for ext in ("", ".js", ".cjs", ".mjs")
                 if (c := _safe_resolve_under(pkg_dir, f"{raw_main}{ext}")) and c.is_file()),
                None,
            )
            if main_path is None:
                diagnostics.append(
                    f"Electron manifest {rel_pkg} declares main={main_field!r}, "
                    "but that file does not exist"
                )
                continue
        pkg_scripts = [p for p in buckets["js"] if p == pkg_dir or pkg_dir in p.parents]
        if main_path is not None and main_path not in pkg_scripts:
            pkg_scripts.insert(0, main_path)
        has_window = has_load = False
        window_script: Path | None = None
        for script_path in pkg_scripts:
            stripped = _strip_c_comments(_read_text(script_path), blank_strings=True)
            if _ELECTRON_WINDOW_RE.search(stripped):
                has_window, window_script = True, window_script or script_path
            has_load = has_load or bool(_ELECTRON_LOAD_RE.search(stripped))
        if not (has_window and has_load):
            diagnostics.append(
                f"Electron package {rel_pkg} does not construct a BrowserWindow/WebContentsView "
                "and load a UI via loadFile()/loadURL()"
            )
            continue
        rel_entry = (main_path or window_script or pkg_path).relative_to(ws_root).as_posix()
        resolved_html, _has_load_file, has_load_url, elec_diags = _resolve_electron_renderer(
            pkg_scripts=pkg_scripts,
            pkg_dir=pkg_dir,
            rel_pkg=rel_pkg,
            ws_root=ws_root,
            html_files=html_files,
        )
        if resolved_html is not None:
            rel_html = resolved_html.relative_to(ws_root).as_posix()
            return _DesktopScanResult(_DesktopSurface(
                "electron", f"electron {rel_entry}",
                f"verified Electron shell at {rel_entry} with renderer {rel_html}", resolved_html,
            ))
        if has_load_url:
            return _DesktopScanResult(
                _DesktopSurface(
                    "electron", f"electron {rel_entry}",
                    f"verified Electron shell at {rel_entry} (loadURL mode)",
                    requires_http_boot=True,
                ),
                diagnostics=tuple(elec_diags),
            )
        diagnostics.extend(elec_diags or [
            f"Electron package {rel_pkg} calls loadFile() without any real HTML renderer (.html)"
        ])

    # 2. Tauri / Wails / Neutralino web-shell frameworks
    for fw_name in ("tauri", "wails", "neutralino"):
        for cfg_path in buckets[fw_name]:
            rel_cfg = cfg_path.relative_to(ws_root).as_posix()
            try:
                cfg_data = json.loads(_read_text(cfg_path))
            except json.JSONDecodeError:
                diagnostics.append(f"{fw_name} config {rel_cfg} is not valid JSON")
                continue
            if not isinstance(cfg_data, dict):
                diagnostics.append(f"{fw_name} config {rel_cfg} must be a JSON object")
                continue
            best_html, needs_http, shell_diag = _resolve_web_shell_renderer(
                fw_name, cfg_path, cfg_data, ws_root, html_files
            )
            if best_html is not None:
                rel_html = best_html.relative_to(ws_root).as_posix()
                return _DesktopScanResult(_DesktopSurface(
                    fw_name, f"{fw_name} {rel_cfg}",
                    f"verified {fw_name} shell ({rel_cfg}) with renderer {rel_html}", best_html,
                ))
            if needs_http:
                return _DesktopScanResult(_DesktopSurface(
                    fw_name, f"{fw_name} {rel_cfg}",
                    f"verified {fw_name} shell ({rel_cfg}) (HTTP URL mode)",
                    requires_http_boot=True,
                ))
            diagnostics.append(
                shell_diag
                or f"{fw_name} config {rel_cfg} found without any real HTML renderer file (.html)"
            )

    # 3. Native Python desktop GUI (AST-verified)
    for py_path in buckets["py"]:
        rel_py = py_path.relative_to(ws_root).as_posix()
        toolkit, diag = _inspect_python_gui_file(py_path, rel_py)
        if diag:
            diagnostics.append(diag)
        if toolkit is not None:
            return _DesktopScanResult(_DesktopSurface(
                f"python:{toolkit}", f"python {rel_py}",
                f"verified native Python desktop GUI ({toolkit}) at {rel_py}",
            ))

    # 4. Native Rust, .NET, JVM, Swift, C/C++ desktop GUIs
    rust_crate = next(
        (m.group(1) for p in buckets["cargo"]
         if (m := _RUST_GUI_CRATES_RE.search(_read_text(p))) is not None),
        None,
    )
    if rust_crate is not None:
        for rs_path in buckets["rs"]:
            rs_code = _strip_c_comments(_read_text(rs_path), blank_strings=True)
            if _RUST_GUI_ENTRY_RE.search(rs_code):
                rel_rs = rs_path.relative_to(ws_root).as_posix()
                return _DesktopScanResult(_DesktopSurface(
                    f"rust:{rust_crate}", f"cargo {rel_rs}",
                    f"verified native Rust desktop GUI ({rust_crate}) at {rel_rs}",
                ))
    if any(_DOTNET_GUI_CSPROJ_RE.search(_read_text(p)) for p in buckets["csproj"]):
        for dn_path in buckets["dotnet"]:
            if _DOTNET_GUI_ENTRY_RE.search(_strip_c_comments(_read_text(dn_path))):
                rel_dn = dn_path.relative_to(ws_root).as_posix()
                return _DesktopScanResult(_DesktopSurface(
                    "dotnet-gui", f"dotnet {rel_dn}",
                    f"verified native .NET desktop GUI at {rel_dn}",
                ))
    for bucket, fw_label, import_re, entry_re, blank_str in _NATIVE_SOURCE_PATTERNS:
        for src_path in buckets[bucket]:
            stripped = _strip_c_comments(_read_text(src_path), blank_strings=blank_str)
            if import_re.search(stripped) and entry_re.search(stripped):
                rel_src = src_path.relative_to(ws_root).as_posix()
                return _DesktopScanResult(_DesktopSurface(
                    fw_label, f"{bucket} {rel_src}",
                    f"verified native {fw_label} desktop entrypoint at {rel_src}",
                ))
    return _DesktopScanResult(surface=None, diagnostics=tuple(diagnostics))


def _probe_static_html_renderer(
    *, workspace: Path, html_path: Path, screenshot_path: Path
) -> tuple[str | None, list[str]]:
    """Serve a desktop HTML renderer read-only over loopback and probe render/pageerror."""
    ws_root = workspace.resolve()
    try:
        resolved_html = html_path.resolve(strict=True)
        if not stat.S_ISREG(resolved_html.lstat().st_mode):
            return None, []
        rel_entry = resolved_html.relative_to(ws_root).as_posix()
    except (OSError, ValueError):
        return None, []

    class _ReadOnlyRendererHandler(BaseHTTPRequestHandler):
        def _reply(self, status: int, body: bytes = b"", ctype: str = "") -> None:
            self.send_response(status)
            if ctype:
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body:
                self.wfile.write(body)

        def do_GET(self) -> None:
            decoded = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path).lstrip("/")
            target = (
                _safe_resolve_under(ws_root, decoded)
                if decoded and "\x00" not in decoded
                else None
            )
            if target is None:
                return self._reply(404)
            try:
                st = target.lstat()
                if not stat.S_ISREG(st.st_mode):
                    return self._reply(404)
                if st.st_size > _MAX_STATIC_SERVE_BYTES:
                    return self._reply(413)
                data = target.read_bytes()
            except OSError:
                return self._reply(404)
            suffix = target.suffix.lower()
            ctype = (
                "text/html; charset=utf-8" if suffix in _DESKTOP_HTML_EXTS
                else "application/javascript; charset=utf-8" if suffix in {".js", ".mjs"}
                else "text/css; charset=utf-8" if suffix == ".css"
                else (mimetypes.guess_type(target.name)[0] or "application/octet-stream")
            )
            self._reply(200, data, ctype)

        def log_message(self, format: str, *args: Any) -> None:
            return

    try:
        server = ThreadingHTTPServer(("127.0.0.1", 0), _ReadOnlyRendererHandler)
    except OSError as exc:
        return None, [f"Static HTML renderer server failed ({type(exc).__name__}): {exc}"]
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        quoted = urllib.parse.quote(rel_entry, safe="/")
        return _probe_browser_render(f"http://127.0.0.1:{port}/{quoted}", screenshot_path)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def _read_text(path: Path, *, max_bytes: int = 256 * 1024) -> str:
    try:
        with path.open("rb") as handle:
            return handle.read(max_bytes).decode("utf-8", errors="replace")
    except OSError:
        return ""


def _strip_js_comments_and_strings(source: str) -> str:
    return _JS_COMMENT_OR_STRING_RE.sub(
        lambda m: '""' if m.group(1) is not None else " ",
        source,
    )


@functools.lru_cache(maxsize=8)
def _node_supports_strip_types(node_bin: str) -> bool:
    """Return True when ``node_bin`` is Node >= 22.6 (supports ``--experimental-strip-types``)."""
    try:
        proc = subprocess.run(
            [node_bin, "-v"], capture_output=True, text=True, timeout=3.0, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return False
    match = re.search(r"v(\d+)\.(\d+)", proc.stdout or "")
    if match is None:
        return False
    return (int(match.group(1)), int(match.group(2))) >= (22, 6)


def _node_entrypoint(rel_path: str, *, node: str | None) -> _ServerCommand | None:
    suffix = Path(rel_path).suffix.lower()
    if suffix in _NODE_TS_EXTS:
        if node is not None and _node_supports_strip_types(node):
            return _ServerCommand(
                (node, "--experimental-strip-types", rel_path),
                f"node --experimental-strip-types {rel_path}",
            )
        tsx = shutil.which("tsx")
        if tsx is not None:
            return _ServerCommand((tsx, rel_path), f"tsx {rel_path}")
        return None
    if node is None:
        return None
    return _ServerCommand((node, rel_path), f"node {rel_path}")


def _nested_python_module(workspace: Path, rel_path: str) -> str | None:
    rel = Path(rel_path)
    parts = list(rel.with_suffix("").parts)
    if (
        len(parts) >= 2
        and parts[0] == "src"
        and (workspace / "src" / parts[1] / "__init__.py").is_file()
    ):
        return ".".join(parts[1:])
    if len(parts) >= 2 and (workspace / parts[0] / "__init__.py").is_file():
        return ".".join(parts)
    return None


def _discover_nested_server_command(workspace: Path, *, node: str | None) -> _ServerCommand | None:
    """Discover a nested Node/TS or Python server entrypoint outside test/ignored directories."""
    ws_root = workspace.resolve()
    candidates: list[tuple[int, int, int, str, _ServerCommand]] = []
    scanned = 0
    for dirpath, dirnames, filenames in os.walk(ws_root, followlinks=False):
        current = Path(dirpath)
        rel_dir = current.relative_to(ws_root)
        depth = 0 if rel_dir == Path(".") else len(rel_dir.parts)
        if depth >= _DISCOVERY_MAX_DEPTH:
            dirnames[:] = []
        else:
            dirnames[:] = sorted(
                n for n in dirnames
                if n not in _DISCOVERY_IGNORED_DIRS and not (current / n).is_symlink()
            )
        if depth == 0:
            continue
        for filename in sorted(filenames):
            if scanned >= _DISCOVERY_MAX_FILES:
                break
            path = current / filename
            if path.is_symlink():
                continue
            scanned += 1
            stem = path.stem.lower()
            stem_rank = _DISCOVERY_STEM_PRIORITY.get(stem)
            if stem_rank is None:
                continue
            suffix = path.suffix.lower()
            rel = path.relative_to(ws_root).as_posix()
            if suffix in _NODE_ENTRY_EXTS:
                cmd = _node_entrypoint(rel, node=node)
                if cmd is None:
                    continue
                raw_js = _read_text(path, max_bytes=64 * 1024)
                if _NODE_ELECTRON_IMPORT_RE.search(raw_js):
                    continue
                stripped = _strip_js_comments_and_strings(raw_js)
                if not _NODE_SERVER_SIGNAL_RE.search(stripped):
                    continue
                main_rank = 0 if _NODE_MAIN_GUARD_RE.search(stripped) else 1
                candidates.append((main_rank, stem_rank, depth, rel, cmd))
            elif suffix == ".py":
                raw = _read_text(path, max_bytes=64 * 1024)
                code = "\n".join(ln for ln in raw.splitlines() if not ln.lstrip().startswith("#"))
                is_asgi = _looks_asgi(code)
                if not is_asgi and not _PYTHON_SERVER_SIGNAL_RE.search(code):
                    continue
                main_rank = 0 if (is_asgi or _PYTHON_MAIN_GUARD_RE.search(code)) else 1
                py_cmd = _python_entrypoint(workspace, rel, _nested_python_module(workspace, rel))
                candidates.append((main_rank, stem_rank, depth, rel, py_cmd))
        if scanned >= _DISCOVERY_MAX_FILES:
            break
    if not candidates:
        return None
    return min(candidates, key=lambda item: item[:4])[4]


def _package_start_script(package_json: Path) -> str | None:
    try:
        data = json.loads(_read_text(package_json))
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    scripts = data.get("scripts")
    if isinstance(scripts, dict):
        start = scripts.get("start")
        if isinstance(start, str) and start.strip():
            return start
    return None


def _looks_asgi(source: str) -> bool:
    return bool(
        re.search(
            r"(?m)^\s*(?:from\s+fastapi\s+import|import\s+fastapi\b)"
            r"|FastAPI\(|Starlette\(|ASGIApp|Quart\(|Litestar\(",
            source,
        )
    )


def _asgi_app_name(source: str) -> str:
    match = _ASGI_APP_RE.search(source)
    return match.group(1) if match is not None else "app"


def _python_entrypoint(workspace: Path, rel_path: str, module: str | None) -> _ServerCommand:
    source = _read_text(workspace / rel_path)
    if _looks_asgi(source) and importlib.util.find_spec("uvicorn") is not None:
        target_module = module or Path(rel_path).stem
        app_name = _asgi_app_name(source)
        return _ServerCommand(
            (
                sys.executable,
                "-m",
                "uvicorn",
                f"{target_module}:{app_name}",
                "--host",
                "127.0.0.1",
                "--port",
                "{port}",
            ),
            f"uvicorn {target_module}:{app_name}",
        )
    if module is not None:
        package = module.split(".", 1)[0]
        if (workspace / package / "__init__.py").is_file():
            return _ServerCommand((sys.executable, "-m", module), f"python -m {module}")
    return _ServerCommand((sys.executable, rel_path), f"python {rel_path}")


def _discover_server_command(workspace: Path) -> _ServerCommand | None:
    for name in ("run.sh", "start.sh"):
        candidate = workspace / name
        if candidate.is_file() and not candidate.is_symlink():
            return _ServerCommand(("bash", name), f"bash {name}")
    package_json = workspace / "package.json"
    if package_json.is_file() and not package_json.is_symlink():
        npm = shutil.which("npm")
        if _package_start_script(package_json) is not None and npm is not None:
            return _ServerCommand((npm, "start"), "npm start")
    node = shutil.which("node")
    for entry in _ROOT_NODE_ENTRIES:
        candidate = workspace / entry
        if candidate.is_file() and not candidate.is_symlink():
            source = _read_text(candidate, max_bytes=32 * 1024)
            if _NODE_ELECTRON_IMPORT_RE.search(source):
                continue
            if entry not in _LEGACY_ROOT_NODE_ENTRIES and not _NODE_SERVER_SIGNAL_RE.search(
                _strip_js_comments_and_strings(source)
            ):
                continue
            cmd = _node_entrypoint(entry, node=node)
            if cmd is not None:
                return cmd
    for rel_path, module in (
        ("app/main.py", "app.main"),
        ("backend/app.py", "backend.app"),
        ("backend/main.py", "backend.main"),
        ("app.py", None),
        ("main.py", None),
        ("run.py", None),
        ("server.py", None),
    ):
        candidate = workspace / rel_path
        if candidate.is_file() and not candidate.is_symlink():
            return _python_entrypoint(workspace, rel_path, module)
    return _discover_nested_server_command(workspace, node=node)


def _top_level_listing(workspace: Path) -> str:
    try:
        entries = sorted(workspace.iterdir(), key=lambda item: item.name)
    except OSError:
        return "(unreadable workspace)"
    names = [f"{entry.name}/" if entry.is_dir() else entry.name for entry in entries[:30]]
    return ", ".join(names) if names else "(empty workspace)"


def _ensure_no_symlink_components(root: Path, rel: Path) -> Path:
    """Resolve ``root / rel`` while rejecting any symlink along ``rel`` or root escape."""
    root_resolved = root.resolve()
    if rel.is_absolute() or ".." in rel.parts:
        raise ValueError(f"Unsafe overlay path outside workspace: {rel}")
    cursor = root_resolved
    for part in rel.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError(f"Refusing to traverse symlink during materialization: {rel}")
    resolved = cursor.resolve()
    if resolved != root_resolved and root_resolved not in resolved.parents:
        raise ValueError(f"Overlay target escapes sandbox root: {rel}")
    return cursor


def _copy_overlay_safely(overlay_dir: Path, workspace: Path) -> None:
    """Copy ``overlay_dir`` into ``workspace`` without following any symlinks."""
    if overlay_dir.is_symlink():
        raise ValueError(f"Refusing symlinked overlay root: {overlay_dir}")
    if workspace.is_symlink():
        raise ValueError(f"Refusing symlinked workspace root: {workspace}")
    src_root = overlay_dir.resolve()
    dst_root = workspace.resolve()
    for dirpath, dirnames, filenames in os.walk(src_root, followlinks=False):
        current_src = Path(dirpath)
        rel_dir = current_src.relative_to(src_root)
        if rel_dir != Path("."):
            target_dir = _ensure_no_symlink_components(dst_root, rel_dir)
            target_dir.mkdir(parents=True, exist_ok=True)
        for dirname in list(dirnames):
            src_sub = current_src / dirname
            if src_sub.is_symlink():
                raise ValueError(
                    f"Refusing symlink directory in overlay: {src_sub.relative_to(src_root)}"
                )
        for filename in filenames:
            src_file = current_src / filename
            rel_file = src_file.relative_to(src_root)
            if src_file.is_symlink():
                raise ValueError(f"Refusing symlink file in overlay: {rel_file}")
            dst_file = _ensure_no_symlink_components(dst_root, rel_file)
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dst_file, follow_symlinks=False)


def _port_accepting(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.2)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def _free_port() -> int:
    for _ in range(16):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = int(sock.getsockname()[1])
        if not _port_accepting(port):
            return port
    raise RuntimeError("Could not allocate a free loopback port")


def _product_env(
    *, workspace: Path, workspace_root: Path, data_dir: Path, port: int
) -> dict[str, str]:
    """Construct an allowlisted, secret-free runtime environment with isolated HOME."""
    ws = workspace.resolve()
    host = workspace_root.resolve()
    env: dict[str, str] = {}
    for key in _ENV_ALLOWLIST:
        val = os.environ.get(key)
        if val is not None:
            env[key] = val

    venv_candidates = [ws / ".venv"]
    if host != ws:
        venv_candidates.append(host / ".venv")
    current_prefix = Path(sys.executable).resolve().parent.parent
    if (current_prefix / "pyvenv.cfg").exists() and current_prefix not in venv_candidates:
        venv_candidates.append(current_prefix)
    for venv_dir in venv_candidates:
        bin_dir = venv_dir / "bin"
        if bin_dir.is_dir():
            env["VIRTUAL_ENV"] = str(venv_dir)
            existing_path = env.get("PATH", "")
            env["PATH"] = f"{bin_dir}{os.pathsep}{existing_path}" if existing_path else str(bin_dir)
            break

    python_roots: list[str] = []
    src_dir = ws / "src"
    if src_dir.is_dir():
        python_roots.append(str(src_dir))
    python_roots.append(str(ws))
    env["PYTHONPATH"] = os.pathsep.join(python_roots)

    home_dir = data_dir / "home"
    tmp_dir = data_dir / "tmp"
    uploads_dir = data_dir / "uploads"
    for directory in (home_dir, tmp_dir, uploads_dir):
        directory.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "app.db"
    env.update(
        {
            "HOME": str(home_dir),
            "XDG_CONFIG_HOME": str(home_dir / ".config"),
            "XDG_CACHE_HOME": str(home_dir / ".cache"),
            "XDG_DATA_HOME": str(home_dir / ".local" / "share"),
            "PYTHONUNBUFFERED": "1",
            "PORT": str(port),
            "HOST": "127.0.0.1",
            "DATA_DIR": str(data_dir),
            # Server frameworks use different names for the same isolated SQLite file.
            "DB_PATH": str(db_path),
            "SQLITE_PATH": str(db_path),
            "DATABASE_PATH": str(db_path),
            "OLYMPUS_DB_PATH": str(data_dir / "olympus.db"),
            "OLYMPUS_UPLOAD_DIR": str(uploads_dir),
            "BLACKNOTE_PORT": str(port),
            "BLACKNOTE_HOST": "127.0.0.1",
            "BLACKNOTE_DB_PATH": str(data_dir / "blacknote.db"),
            "UPLOAD_DIR": str(uploads_dir),
            "TMPDIR": str(tmp_dir),
            "TEMP": str(tmp_dir),
            "TMP": str(tmp_dir),
        }
    )
    return env


def _http_request(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 2.0,
) -> tuple[int, str, str] | None:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            body = response.read(200_000).decode("utf-8", errors="replace")
            return response.status, response.headers.get("content-type", ""), body
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(200_000).decode("utf-8", errors="replace")
        except OSError:
            body = ""
        return exc.code, exc.headers.get("content-type", "") if exc.headers else "", body
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


def _http_get(url: str, *, timeout: float = 2.0) -> tuple[int, str, str] | None:
    return _http_request(url, method="GET", timeout=timeout)


def _media_type(content_type: str) -> str:
    return content_type.split(";", 1)[0].strip().lower()


def _proc_tree_pids(root_pid: int) -> set[int]:
    """Return ``root_pid`` plus every descendant or member of its process group on Linux."""
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return {root_pid}
    children: dict[int, list[int]] = {}
    same_pgid: set[int] = set()
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            stat_text = (entry / "stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rparen = stat_text.rfind(")")
        if rparen == -1:
            continue
        fields = stat_text[rparen + 2 :].split()
        if len(fields) < 3:
            continue
        try:
            ppid = int(fields[1])
            pgid = int(fields[2])
        except ValueError:
            continue
        children.setdefault(ppid, []).append(pid)
        if pgid == root_pid:
            same_pgid.add(pid)
    owned: set[int] = {root_pid} | same_pgid
    stack = list(owned)
    while stack:
        current = stack.pop()
        for child in children.get(current, ()):
            if child not in owned:
                owned.add(child)
                stack.append(child)
    return owned


def _listening_socket_inodes(port: int) -> set[str] | None:
    """Return Linux socket inodes listening on ``port``, or ``None`` without ``/proc/net/tcp``."""
    paths = [Path("/proc/net/tcp"), Path("/proc/net/tcp6")]
    readable = [path for path in paths if path.is_file()]
    if not readable:
        return None
    target_hex = f"{port:04X}"
    inodes: set[str] = set()
    for table in readable:
        try:
            lines = table.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines[1:]:
            parts = line.split()
            if len(parts) < 10:
                continue
            local_addr = parts[1]
            state = parts[3]
            inode = parts[9]
            if state != "0A" or ":" not in local_addr:
                continue
            _, port_hex = local_addr.rsplit(":", 1)
            if port_hex.upper() == target_hex and inode.isdigit() and inode != "0":
                inodes.add(inode)
    return inodes


def _port_owned_by_process_tree(root_pid: int, port: int) -> bool | None:
    """Verify ``port`` is listened on by ``root_pid``'s process tree on Linux.

    Returns ``None`` when ``/proc`` socket tables are unavailable (non-Linux).
    """
    inodes = _listening_socket_inodes(port)
    if inodes is None:
        return None
    if not inodes:
        return False
    targets = {f"socket:[{inode}]" for inode in inodes}
    for pid in _proc_tree_pids(root_pid):
        fd_dir = Path("/proc") / str(pid) / "fd"
        try:
            entries = list(fd_dir.iterdir())
        except OSError:
            continue
        for fd in entries:
            try:
                link = os.readlink(fd)
            except OSError:
                continue
            if link in targets:
                return True
    return False


def _stop_process(process: subprocess.Popen[str]) -> None:
    pgid = process.pid
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, signal.SIGTERM)
    if process.poll() is None:
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=5)
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, signal.SIGKILL)
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(timeout=5)


def _wait_for_readiness(
    *, port: int, process: subprocess.Popen[str], timeout: float
) -> tuple[bool, int, str]:
    deadline = time.monotonic() + timeout
    foreign_listener_seen = False
    while time.monotonic() < deadline:
        if process.poll() is not None:
            code = process.returncode if process.returncode is not None else 1
            return False, code, f"server exited early (exit_code={code})"
        owned = _port_owned_by_process_tree(process.pid, port)
        if owned is False:
            if _port_accepting(port):
                foreign_listener_seen = True
            time.sleep(0.1)
            continue
        for path in _READINESS_PATHS:
            if _http_get(f"http://127.0.0.1:{port}{path}") is not None:
                if _port_owned_by_process_tree(process.pid, port) is False:
                    foreign_listener_seen = True
                    continue
                if process.poll() is not None:
                    code = process.returncode if process.returncode is not None else 1
                    return False, code, f"server exited during readiness probe (exit_code={code})"
                return True, 0, f"server responded on 127.0.0.1:{port}"
        time.sleep(0.1)
    if foreign_listener_seen:
        return (
            False,
            0,
            f"port 127.0.0.1:{port} was served by a different process, not the booted server",
        )
    return False, 0, f"server never became ready within {timeout:g}s (exit_code=0)"


def _spec_route_hints(spec: GoalSpec) -> tuple[list[str], list[str]]:
    """Extract static ``GET`` and ``POST`` routes explicitly named in the frozen GoalSpec."""
    get_paths: list[str] = []
    post_paths: list[str] = []
    sources = list(spec.observable_surfaces) + list(spec.test_seams)
    for req in spec.requirements:
        sources.extend(req.acceptance_criteria)
    for text in sources:
        for method, raw_path in _ROUTE_HINT_RE.findall(text):
            path = raw_path.rstrip(".,;:)'\"")
            if "{" in path or "}" in path or "/:" in path or "*" in path:
                continue
            target = get_paths if method == "GET" else post_paths
            if path not in target:
                target.append(path)
    return get_paths, post_paths


def _spec_requires_persistence(spec: GoalSpec) -> bool:
    texts = [spec.goal, *spec.constraints, *spec.assumptions]
    for req in spec.requirements:
        texts.append(req.description)
        texts.extend(req.acceptance_criteria)
    return any(_PERSISTENCE_HINT_RE.search(text) for text in texts)


class _LocalWebAssetParser(HTMLParser):
    """Collect local relative `<script src>` and `<link rel=stylesheet href>` references."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.assets: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "").strip() for k, v in attrs}
        lower_tag = tag.lower()
        if lower_tag == "script":
            ref = attr_map.get("src", "")
            if ref and _is_local_asset_ref(ref):
                self.assets.append(("script", ref))
        elif lower_tag == "link":
            rels = {tok.lower() for tok in attr_map.get("rel", "").split()}
            ref = attr_map.get("href", "")
            if "stylesheet" in rels and ref and _is_local_asset_ref(ref):
                self.assets.append(("stylesheet", ref))


def _is_local_asset_ref(ref: str) -> bool:
    cleaned = ref.strip()
    if not cleaned or cleaned.startswith("#"):
        return False
    parsed = urllib.parse.urlsplit(cleaned)
    return not parsed.scheme and not parsed.netloc


def _extract_local_web_assets(html_body: str) -> list[tuple[str, str]]:
    parser = _LocalWebAssetParser()
    try:
        parser.feed(html_body)
        parser.close()
    except Exception:  # noqa: BLE001 - malformed HTML still yields parsed prefix
        pass
    seen: set[tuple[str, str]] = set()
    ordered: list[tuple[str, str]] = []
    for item in parser.assets:
        if item not in seen:
            seen.add(item)
            ordered.append(item)
        if len(ordered) >= _MAX_WEB_ASSETS:
            break
    return ordered


def _probe_web_assets(base_url: str, html_body: str) -> tuple[bool, list[str], int]:
    """Verify every local `<script src>` and `<link rel=stylesheet>` serves non-HTML 200."""
    assets = _extract_local_web_assets(html_body)
    if not assets:
        return True, [], 0
    expected_netloc = urllib.parse.urlsplit(base_url).netloc
    failures: list[str] = []
    for kind, ref in assets:
        asset_url = urllib.parse.urljoin(f"{base_url}/", ref)
        if urllib.parse.urlsplit(asset_url).netloc != expected_netloc:
            continue
        resp = _http_get(asset_url)
        if resp is None:
            failures.append(f"Linked {kind} {ref} returned no HTTP response")
            continue
        status, content_type, body = resp
        if status != 200:
            failures.append(f"Linked {kind} {ref} returned HTTP {status} (expected 200)")
            continue
        if not body.strip():
            failures.append(f"Linked {kind} {ref} returned an empty body")
            continue
        if _media_type(content_type) in _HTML_MEDIA_TYPES:
            failures.append(
                f"Linked {kind} {ref} returned HTML instead of {kind} "
                f"(content-type={content_type or 'none'})"
            )
    return not failures, failures, len(assets)


def _probe_web_surface_with_body(url: str) -> tuple[bool, str, str]:
    response = _http_get(url)
    if response is None:
        return False, "GET / returned no HTTP response", ""
    status, content_type, body = response
    if status != 200:
        return False, f"GET / returned HTTP {status} (expected 200)", body
    if not body.strip():
        return False, "GET / returned an empty body", body
    mtype = _media_type(content_type)
    if mtype not in _HTML_MEDIA_TYPES:
        return (
            False,
            f"GET / did not declare an HTML content-type (content-type={content_type or 'none'})",
            body,
        )
    lowered_body = body[:4_000].lower()
    if not any(marker in lowered_body for marker in _HTML_MARKERS):
        return (
            False,
            "GET / did not return an HTML/UI body "
            f"(content-type={content_type or 'none'}, {len(body)} bytes)",
            body,
        )
    return (
        True,
        f"GET / served HTML ({len(body)} bytes, content-type={content_type or 'none'})",
        body,
    )


def _probe_web_surface(url: str) -> tuple[bool, str]:
    ok, detail, _body = _probe_web_surface_with_body(url)
    return ok, detail


def _is_valid_api_response(path: str, content_type: str, body: str) -> bool:
    mtype = _media_type(content_type)
    if mtype in _HTML_MEDIA_TYPES:
        return False
    stripped = body.strip()
    if not stripped:
        return False
    if mtype == "application/json" or mtype.endswith("+json"):
        try:
            json.loads(stripped)
            return True
        except json.JSONDecodeError:
            return False
    if path in _HEALTH_PATHS and mtype == "text/plain":
        lowered = stripped.lower()
        return not any(marker in lowered for marker in _HTML_MARKERS)
    return False


def _probe_api_surface(base_url: str, spec: GoalSpec) -> tuple[bool, str]:
    spec_gets, _ = _spec_route_hints(spec)
    candidates: list[str] = []
    for path in (*spec_gets, *_API_SURFACE_PATHS):
        if path not in candidates:
            candidates.append(path)
    observed: list[str] = []
    for path in candidates:
        response = _http_get(f"{base_url}{path}")
        if response is None:
            observed.append(f"{path}->no-response")
            continue
        status, content_type, body = response
        mtype = _media_type(content_type) or "none"
        observed.append(f"{path}->{status}({mtype})")
        if status == 200 and _is_valid_api_response(path, content_type, body):
            return True, f"{path} returned HTTP 200 {mtype} ({', '.join(observed)})"
    return False, f"no healthy non-HTML API surface found ({', '.join(observed)})"


def _probe_declared_get_routes(base_url: str, spec: GoalSpec) -> list[str]:
    """Verify static ``GET`` routes declared in ``GoalSpec`` do not 404/405/5xx."""
    spec_gets, _ = _spec_route_hints(spec)
    failures: list[str] = []
    for path in spec_gets:
        if path == "/":
            continue
        response = _http_get(f"{base_url}{path}")
        if response is None:
            failures.append(f"Declared GoalSpec route GET {path} returned no response")
            continue
        status = response[0]
        if status in (404, 405) or status >= 500:
            failures.append(f"Declared GoalSpec route GET {path} returned HTTP {status}")
    return failures


def _attempt_persistence_write(
    base_url: str, spec: GoalSpec
) -> tuple[_PersistenceProbe | None, str, str]:
    """When GoalSpec declares a matching static POST+GET path, write a probe record on boot 1."""
    spec_gets, spec_posts = _spec_route_hints(spec)
    shared = [path for path in spec_posts if path in spec_gets and path != "/"]
    if not shared:
        return None, "none", ""
    marker = f"olympus-persist-{new_id('probe')}"
    payload = {
        "title": marker,
        "name": marker,
        "body": marker,
        "content": marker,
        "text": marker,
    }
    observed: list[str] = []
    saw_auth_gate = False
    for path in shared:
        resp = _http_request(f"{base_url}{path}", method="POST", payload=payload)
        if resp is None:
            observed.append(f"POST {path}->no-response")
            continue
        status = resp[0]
        observed.append(f"POST {path}->{status}")
        if status in (401, 403):
            saw_auth_gate = True
            continue
        if status not in (200, 201):
            continue
        read_back = _http_get(f"{base_url}{path}")
        if read_back is not None and read_back[0] == 200 and marker in read_back[2]:
            return _PersistenceProbe(path=path, marker=marker), "written", (
                f"wrote and read back probe on {path}"
            )
        observed.append(
            f"GET {path}->"
            f"{read_back[0] if read_back is not None else 'no-response'}(missing-marker)"
        )
    if saw_auth_gate and all(
        entry.endswith("->401") or entry.endswith("->403") for entry in observed
    ):
        return None, "auth_gated", f"auth-gated write surface ({', '.join(observed)})"
    return None, "failed", f"persistence write probe did not succeed ({', '.join(observed)})"


def _snapshot_data_dir(data_dir: Path) -> dict[str, tuple[int, str]]:
    """Return ``{rel_path: (size_bytes, sha256)}`` for persistent files under ``data_dir``."""
    snapshot: dict[str, tuple[int, str]] = {}
    if not data_dir.is_dir():
        return snapshot
    for dirpath, dirnames, filenames in os.walk(data_dir, followlinks=False):
        rel_dir = Path(dirpath).relative_to(data_dir)
        if rel_dir == Path("."):
            dirnames[:] = [name for name in dirnames if name not in _IGNORED_DATA_SUBDIRS]
        for filename in filenames:
            path = Path(dirpath) / filename
            if path.is_symlink():
                continue
            try:
                raw = path.read_bytes()
            except OSError:
                continue
            rel = path.relative_to(data_dir).as_posix()
            snapshot[rel] = (len(raw), hashlib.sha256(raw).hexdigest())
    return snapshot


def _probe_browser_render(url: str, screenshot_path: Path) -> tuple[str | None, list[str]]:
    """Load ``url`` in Playwright Chromium, capture a screenshot, and collect uncaught JS errors.

    Returns ``(screenshot_path, page_errors)`` on render, ``(None, [])`` when Playwright
    is not installed, or ``(None, [diagnostic_error])`` when browser launch/capture raises.
    """
    if importlib.util.find_spec("playwright") is None:
        return None, []
    page_errors: list[str] = []
    try:
        sync_api = importlib.import_module("playwright.sync_api")
        with sync_api.sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                page.on("pageerror", lambda exc: page_errors.append(str(exc)))
                page.goto(url, wait_until="load", timeout=15_000)
                with contextlib.suppress(Exception):
                    page.wait_for_load_state("networkidle", timeout=3_000)
                screenshot_path.parent.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(screenshot_path))
            finally:
                browser.close()
    except Exception as exc:  # noqa: BLE001 - screenshots are best-effort; preserve error diagnostics
        err_msg = f"Browser render probe error ({type(exc).__name__}): {exc}".strip()
        return None, [err_msg]
    return str(screenshot_path), page_errors


def _capture_screenshot(url: str, screenshot_path: Path) -> str | None:
    shot, _errors = _probe_browser_render(url, screenshot_path)
    return shot


def _boot_and_probe(
    *,
    argv: tuple[str, ...],
    workspace: Path,
    workspace_root: Path,
    data_dir: Path,
    spec: GoalSpec,
    kind: DeliverableKind,
    timeout: float,
    boot_index: int,
    log: TextIO,
    screenshot_path: Path | None,
    verify_probe: _PersistenceProbe | None = None,
    journey: BrowserJourney | None = None,
) -> _BootOutcome:
    port = _free_port()
    resolved = tuple(part.replace("{port}", str(port)) for part in argv)
    env = _product_env(
        workspace=workspace, workspace_root=workspace_root, data_dir=data_dir, port=port
    )
    checks: list[dict[str, Any]] = []
    failures: list[str] = []
    log.write(f"\n=== boot {boot_index}: {' '.join(resolved)} (cwd={workspace}) ===\n")
    log.flush()
    process: subprocess.Popen[str] = subprocess.Popen(
        resolved,
        cwd=workspace,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        text=True,
    )
    probe_created: _PersistenceProbe | None = None
    persistence_outcome = "none"
    persistence_detail = ""
    screenshot: str | None = None
    ready = False
    surface_ok = False
    url = f"http://127.0.0.1:{port}"
    try:
        ready, _exit_code, ready_detail = _wait_for_readiness(
            port=port, process=process, timeout=timeout
        )
        checks.append(
            {
                "name": f"boot-{boot_index}",
                "status": "passed" if ready else "failed",
                "detail": ready_detail,
                "port": port,
            }
        )
        if not ready:
            failures.append(f"Boot #{boot_index} failed: {ready_detail}")
            return _BootOutcome(
                port=port,
                url=url,
                ready=False,
                surface_ok=False,
                checks=checks,
                failures=failures,
            )
        html_body = ""
        if kind == DeliverableKind.WEB_APP:
            surface_ok, detail, html_body = _probe_web_surface_with_body(f"{url}/")
        else:
            surface_ok, detail = _probe_api_surface(url, spec)
        checks.append(
            {
                "name": f"primary-surface-{boot_index}",
                "status": "passed" if surface_ok else "failed",
                "detail": detail,
            }
        )
        if not surface_ok:
            failures.append(f"Primary user surface failed on boot #{boot_index}: {detail}")
            return _BootOutcome(
                port=port,
                url=url,
                ready=True,
                surface_ok=False,
                checks=checks,
                failures=failures,
            )

        if kind == DeliverableKind.WEB_APP:
            assets_ok, asset_failures, asset_count = _probe_web_assets(url, html_body)
            if asset_count > 0:
                checks.append(
                    {
                        "name": f"web-assets-{boot_index}",
                        "status": "passed" if assets_ok else "failed",
                        "detail": (
                            f"verified {asset_count} linked local asset(s)"
                            if assets_ok
                            else "; ".join(asset_failures)
                        ),
                    }
                )
                if not assets_ok:
                    failures.extend(asset_failures)
                    return _BootOutcome(
                        port=port,
                        url=url,
                        ready=True,
                        surface_ok=False,
                        checks=checks,
                        failures=failures,
                    )

        route_failures = _probe_declared_get_routes(url, spec)
        if route_failures:
            checks.append(
                {
                    "name": f"spec-routes-{boot_index}",
                    "status": "failed",
                    "detail": "; ".join(route_failures),
                }
            )
            failures.extend(route_failures)
            return _BootOutcome(
                port=port,
                url=url,
                ready=True,
                surface_ok=False,
                checks=checks,
                failures=failures,
            )

        if boot_index == 1:
            probe_created, persistence_outcome, persistence_detail = _attempt_persistence_write(
                url, spec
            )
            if probe_created is not None:
                checks.append(
                    {
                        "name": "persistence-write-1",
                        "status": "passed",
                        "detail": persistence_detail,
                    }
                )
            elif persistence_outcome == "auth_gated":
                checks.append(
                    {
                        "name": "persistence-write-1",
                        "status": "skipped_auth",
                        "detail": persistence_detail,
                    }
                )
        elif verify_probe is not None:
            after = _http_get(f"{url}{verify_probe.path}")
            survived = (
                after is not None
                and after[0] == 200
                and verify_probe.marker in after[2]
            )
            checks.append(
                {
                    "name": "persistence-readback-2",
                    "status": "passed" if survived else "failed",
                    "detail": (
                        f"probe survived restart on {verify_probe.path}"
                        if survived
                        else f"probe written before restart disappeared on {verify_probe.path}"
                    ),
                }
            )
            if not survived:
                failures.append(
                    f"Restart persistence failed: state written to {verify_probe.path} "
                    "before restart was not returned after restart"
                )

        if journey is not None and screenshot_path is not None:
            journey.probe(url, boot_index, screenshot_path)
        elif screenshot_path is not None:
            screenshot, page_errors = _probe_browser_render(url, screenshot_path)
            if screenshot is not None:
                checks.append(
                    {
                        "name": "screenshot",
                        "status": "passed",
                        "detail": screenshot,
                    }
                )
                if page_errors:
                    err_summary = "; ".join(page_errors[:5])
                    checks.append(
                        {
                            "name": "browser-render",
                            "status": "failed",
                            "detail": err_summary,
                        }
                    )
                    failures.append(
                        f"Initial browser render threw uncaught JS error(s): {err_summary}"
                    )
                else:
                    checks.append(
                        {
                            "name": "browser-render",
                            "status": "passed",
                            "detail": "no uncaught JS page errors on initial load",
                        }
                    )
            elif page_errors:
                err_summary = "; ".join(page_errors[:3])
                checks.append(
                    {
                        "name": "screenshot",
                        "status": "error",
                        "detail": err_summary,
                    }
                )
            else:
                checks.append(
                    {
                        "name": "screenshot",
                        "status": "skipped",
                        "detail": "Playwright package is not installed",
                    }
                )
    finally:
        _stop_process(process)
        log.flush()

    if ready and _port_accepting(port):
        foreign_msg = (
            f"Port 127.0.0.1:{port} remained open after stopping boot #{boot_index}; "
            "listener did not belong to the booted process"
        )
        checks.append(
            {"name": f"listener-closed-{boot_index}", "status": "failed", "detail": foreign_msg}
        )
        failures.append(foreign_msg)
        ready = False
        surface_ok = False

    return _BootOutcome(
        port=port,
        url=url,
        ready=ready,
        surface_ok=surface_ok and not failures,
        checks=checks,
        failures=failures,
        screenshot_path=screenshot,
        persistence_probe=probe_created,
        persistence_outcome=persistence_outcome,
        persistence_detail=persistence_detail,
    )


def _delivery_check_failures(
    receipt: dict[str, Any], *, spec: GoalSpec, plan: TaskPlan, run_dir: Path, version: str,
    checks: list[dict[str, Any]],
) -> tuple[list[str], list[str]]:
    """Separate reproducible product failures from evidence that needs re-collection."""
    rid = receipt.get("receipt_id")
    results = receipt.get("results")
    if (
        not isinstance(rid, str)
        or not re.fullmatch(r"delivery-[0-9a-f]{12}", rid)
        or receipt.get("plan_hash") != plan.content_hash
        or receipt.get("spec_hash") != spec.content_hash
        or (plan.spec_id, plan.spec_hash) != (spec.spec_id, spec.content_hash)
        or receipt.get("delivery_version") != version
    ):
        return [], ["Delivery receipt does not match this plan, specification or snapshot"]
    if (
        not isinstance(results, list) or not results
        or len(results) != len(plan.delivery_checks)
    ):
        return [], ["Delivery receipt must contain exactly one result per planned check"]

    failures: list[str] = []
    gaps: list[str] = []
    seen: set[tuple[str, int]] = set()
    valid = {
        (req.id, i) for req in spec.requirements
        for i in range(1, len(req.acceptance_criteria) + 1)
    }
    for i, (check, result) in enumerate(zip(plan.delivery_checks, results, strict=True), 1):
        key = (check.requirement_id, check.criterion_index)
        label = f"Delivery check {i} ({key[0]}#{key[1]})"
        if (
            key in seen or key not in valid
            or not isinstance(result, dict)
            or type(result.get("criterion_index")) is not int
            or (result.get("requirement_id"), result.get("criterion_index")) != key
            or result.get("delivery_version") != version
            or result.get("reason") not in (None, "")
        ):
            gaps.append(f"{label}: missing, duplicate or mismatched evidence")
            continue
        seen.add(key)
        code = result.get("exit_code")
        if type(code) is not int or not 0 <= code < 126:
            gaps.append(f"{label}: invalid exit code")
            continue
        log = run_dir.resolve() / "artifacts" / rid / f"check-{i}.log"
        header = f"command: {check.command}\nexit_code: {code}\n--- stdout ---\n".encode()
        try:
            if log.resolve(strict=True) != log or not stat.S_ISREG(log.lstat().st_mode):
                raise ValueError("not a regular log")
            with log.open("rb") as handle:
                if handle.read(len(header)) != header:
                    raise ValueError("wrong command or exit code")
                handle.seek(0)
                if hashlib.file_digest(handle, "sha256").hexdigest() != result.get("log_hash"):
                    raise ValueError("wrong digest")
        except (OSError, ValueError, RuntimeError):
            message = f"{label}: missing or inconsistent log"
            gaps.append(message)
            checks.append({
                "name": f"delivery_log:{i}:{key[0]}#{key[1]}",
                "status": "unverified",
                "detail": message,
            })
            continue
        if code:
            failures.append(f"{label} exited with code {code}")
    return failures, gaps


def _archive_verification_round(
    artifacts: Path, hashes: dict[str, str], screenshot_sha256: str | None
) -> None:
    """Reuse a repeated report only if the entire archived round still matches."""
    expected = {"report.json": hashes["report"], "boot.log": hashes["boot_log"]}
    if screenshot_sha256:
        expected["home.png"] = screenshot_sha256
    rounds = artifacts / "rounds"
    archive = rounds / hashes["report"]
    if rounds.is_symlink() or archive.is_symlink():
        raise ValueError("Invalid verification archive")
    try:
        archive.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        if {p.name for p in archive.iterdir()} != expected.keys():
            raise ValueError("Verification archive file set changed") from None
    else:
        for name in expected:
            source = artifacts / name
            if source.is_symlink() or not source.is_file():
                raise ValueError("Invalid verification artifact")
            shutil.copyfile(source, archive / name)
    for name, digest in expected.items():
        target = archive / name
        if not stat.S_ISREG(target.lstat().st_mode):
            raise ValueError("Invalid archived artifact")
        with target.open("rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != digest:
                raise ValueError("Verification archive content changed")


def _write_report(
    *,
    report_path: Path,
    spec: GoalSpec,
    plan: TaskPlan,
    checks: list[dict[str, Any]],
    failures: list[str],
    entrypoint: str | None,
    data_dir: Path,
    workspace: Path,
    delivery_receipt: dict[str, Any] | None,
    browser_suite_sha256: str | None,
) -> str:
    payload = {
        "browser_suite_sha256": browser_suite_sha256,
        "passed": not failures,
        "deliverable_kind": spec.deliverable_kind.value if spec.deliverable_kind else None,
        "spec_hash": spec.content_hash,
        "plan_hash": plan.content_hash,
        "entrypoint": entrypoint,
        "delivery_version": delivery_receipt.get("delivery_version") if delivery_receipt else None,
        "data_dir": str(data_dir),
        "materialized_workspace": str(workspace),
        "delivery_receipt_id": (
            delivery_receipt.get("receipt_id") if delivery_receipt is not None else None
        ),
        "checks": checks,
        "failures": failures,
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, indent=2, ensure_ascii=False).encode()
    report_path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def _summary(passed: bool, failures: tuple[str, ...], checks: list[dict[str, Any]]) -> str:
    if passed:
        executed = ", ".join(
            check["name"] for check in checks if check.get("status") == "passed"
        )
        return f"Product verified from a clean data directory ({executed})."
    first = failures[0] if failures else "unknown failure"
    return f"Product verification failed: {first}"


def verify_product_delivery(
    *,
    spec: GoalSpec,
    plan: TaskPlan,
    design: DesignSpec | None = None,
    workspace_root: Path,
    overlay_dir: Path,
    run_dir: Path,
    sandbox_root: Path | str | None = None,
    boot_timeout_seconds: float = 20.0,
    delivery_receipt: dict[str, Any] | None = None,
    expected_suite_digest: str | None = None,
) -> ProductVerificationResult:
    """Verify the composed delivery boots from nothing and serves its primary surface."""
    artifacts = run_dir / "artifacts" / "verify_product"
    artifacts.mkdir(parents=True, exist_ok=True)
    report_path = artifacts / "report.json"
    boot_log_path = artifacts / "boot.log"
    screenshot_path: str | None = None
    checks: list[dict[str, Any]] = []
    failures: list[str] = []
    entrypoint: str | None = None
    ran_http_boot = False
    receipt: dict[str, Any] | None = None
    journey: BrowserJourney | None = None
    sandbox: SandboxHandle | None = None
    workspace: Path | None = None
    data_dir_ctx = tempfile.TemporaryDirectory(prefix="olympus-product-data-")
    data_dir = Path(data_dir_ctx.name)
    try:
        for name in ("home", "tmp", "uploads"):
            (data_dir / name).mkdir(parents=True, exist_ok=True)
        sandbox = create_sandbox(
            workspace_root,
            label=f"{run_dir.name}-{new_id('product')}",
            sandbox_root=sandbox_root,
        )
        workspace = sandbox.workspace_path
        accepted_deletions = sorted(load_accepted_deletions(run_dir))
        if accepted_deletions:
            remove_deleted_paths(workspace, accepted_deletions)
        if overlay_dir.is_dir():
            _copy_overlay_safely(overlay_dir, workspace)
        checks.append(
            {
                "name": "materialize",
                "status": "passed",
                "detail": f"clean sandbox at {workspace}",
            }
        )

        launch = (
            _discover_server_command(workspace) if spec.deliverable_kind in _HTTP_KINDS else None
        )
        if design is not None and spec.deliverable_kind in _HTTP_KINDS:
            stack = technology_stack_check(
                workspace, design, plan, entrypoint=launch.label if launch else None
            )
            checks.append(stack)
            if stack["status"] in {"failed", "unverified"}:
                failures.append(stack["detail"])

        receipt = delivery_receipt
        if receipt is None and plan.delivery_checks:
            receipt = run_delivery_checks(
                plan,
                workspace_root=workspace_root,
                overlay_dir=overlay_dir,
                run_dir=run_dir,
                sandbox_root=sandbox_root,
            )
        delivery_passed = False
        if plan.delivery_checks and not isinstance(receipt, dict):
            receipt = {}
        if receipt is not None:
            delivery_failures, gaps = _delivery_check_failures(
                receipt, spec=spec, plan=plan, run_dir=run_dir, checks=checks,
                version=_delivery_version(workspace, sandbox.base_commit),
            )
            delivery_passed = not delivery_failures and not gaps
            failures.extend(delivery_failures)
            failures.extend(gaps)
            checks.append({
                "name": "delivery_evidence",
                "status": "unverified" if gaps else "passed",
                "detail": "; ".join(gaps) or f"{len(plan.delivery_checks)} matching logs",
            })
            checks.append(
                {
                    "name": "delivery_checks",
                    "status": "failed" if delivery_failures else (
                        "unverified" if gaps else "passed"
                    ),
                    "detail": "; ".join(delivery_failures or gaps)
                    or "all declared delivery checks passed",
                    "receipt_id": receipt.get("receipt_id"),
                }
            )
        else:
            checks.append(
                {
                    "name": "delivery_checks",
                    "status": "skipped",
                    "detail": "no delivery checks declared",
                }
            )

        desktop_http_cmd: _ServerCommand | None = None
        if spec.deliverable_kind == DeliverableKind.DESKTOP:
            scan = _discover_desktop_surface(workspace)
            surface = scan.surface
            if surface is not None and not surface.requires_http_boot:
                entrypoint = surface.entrypoint_label
                checks.append(
                    {"name": "desktop_surface", "status": "passed", "detail": surface.detail}
                )
                if surface.renderer_html is not None:
                    rel_html = surface.renderer_html.relative_to(workspace.resolve()).as_posix()
                    html_size = surface.renderer_html.stat().st_size
                    checks.append({
                        "name": "desktop_renderer", "status": "passed",
                        "detail": f"verified desktop HTML renderer at {rel_html} ({html_size}B)",
                    })
                    screenshot_path, desktop_page_errors = _probe_static_html_renderer(
                        workspace=workspace,
                        html_path=surface.renderer_html,
                        screenshot_path=artifacts / "home.png",
                    )
                    if screenshot_path is not None:
                        checks.append({
                            "name": "screenshot",
                            "status": "passed",
                            "detail": screenshot_path,
                        })
                        if desktop_page_errors:
                            err_summary = "; ".join(desktop_page_errors[:5])
                            checks.append({
                                "name": "browser-render",
                                "status": "failed",
                                "detail": err_summary,
                            })
                            failures.append(
                                "Desktop HTML renderer threw uncaught JS error(s): "
                                f"{err_summary}"
                            )
                        else:
                            checks.append({
                                "name": "browser-render",
                                "status": "passed",
                                "detail": "no uncaught JS page errors on initial load",
                            })
                    elif desktop_page_errors:
                        checks.append({
                            "name": "screenshot",
                            "status": "error",
                            "detail": "; ".join(desktop_page_errors[:3]),
                        })
                    else:
                        checks.append({
                            "name": "screenshot",
                            "status": "skipped",
                            "detail": "Playwright package is not installed",
                        })
                else:
                    checks.append({
                        "name": "desktop_runtime", "status": "skipped_no_display",
                        "detail": (
                            f"{surface.framework} native GUI launch requires a graphical "
                            "display runtime; static surface and syntax checks passed"
                        ),
                    })
            else:
                desktop_http_cmd = _discover_server_command(workspace)
                if (
                    desktop_http_cmd is not None
                    and desktop_http_cmd.label == "npm start"
                    and _is_desktop_framework_start_script(workspace)
                ):
                    desktop_http_cmd = None
                if desktop_http_cmd is None:
                    diag = (
                        f" Diagnostics: {'; '.join(scan.diagnostics)}." if scan.diagnostics else ""
                    )
                    listing = _top_level_listing(workspace)
                    detail = (
                        f"Desktop shell ({surface.entrypoint_label}) uses loadURL(), but no "
                        "local HTML renderer (.html) or runnable local HTML server entrypoint "
                        f"was discovered.{diag} Top-level files: {listing}"
                        if surface is not None and surface.requires_http_boot
                        else (
                            "No runnable desktop GUI surface discovered for "
                            "deliverable_kind=desktop: expected an Electron/Tauri/Wails/"
                            "Neutralino app with HTML renderer, a native GUI window entrypoint "
                            "(Tkinter/PySide/PyQt/wx/Qt/SwiftUI/WPF/Swing/JavaFX/egui/iced), "
                            "or a launchable local HTML UI shell — not an in-memory stub or "
                            f"headless module.{diag} Top-level files: {listing}"
                        )
                    )
                    checks.append({"name": "desktop_surface", "status": "failed", "detail": detail})
                    failures.append(detail)
                else:
                    entrypoint = (
                        f"{surface.entrypoint_label} + {desktop_http_cmd.label}"
                        if surface is not None else desktop_http_cmd.label
                    )
                    checks.append({
                        "name": "desktop_surface", "status": "passed",
                        "detail": (
                            f"{surface.detail}; verifying local HTML shell via "
                            f"{desktop_http_cmd.label}"
                            if surface is not None
                            else f"discovered local desktop HTML shell: {desktop_http_cmd.label}"
                        ),
                    })

        if spec.deliverable_kind in _HTTP_KINDS or desktop_http_cmd is not None:
            is_desktop_http = desktop_http_cmd is not None
            command = desktop_http_cmd if is_desktop_http else launch
            kind = DeliverableKind.WEB_APP if is_desktop_http else spec.deliverable_kind
            assert kind is not None
            if command is None:
                detail = (
                    f"No runnable {kind.value} entrypoint discovered. Top-level files: "
                    f"{_top_level_listing(workspace)}"
                )
                checks.append({"name": "discovery", "status": "failed", "detail": detail})
                failures.append(detail)
            else:
                if not is_desktop_http:
                    entrypoint = command.label
                    checks.append(
                        {"name": "discovery", "status": "passed", "detail": command.label}
                    )
                screenshot_target = (
                    artifacts / "home.png" if kind == DeliverableKind.WEB_APP else None
                )
                suite_path = (
                    None if is_desktop_http else os.environ.get("OLYMPUS_BROWSER_SUITE")
                )
                if screenshot_target is not None and suite_path is not None:
                    try:
                        candidate = BrowserJourney(
                            Path(suite_path), workspace_root, spec.content_hash
                        )
                        if expected_suite_digest and candidate.digest != expected_suite_digest:
                            raise ValueError("Browser suite changed during repair")
                        journey = candidate
                    except (ValueError, RuntimeError, OSError):
                        problem = "Invalid or changed browser suite or GoalSpec mismatch"
                        failures.append(problem)
                        checks.append({
                            "name": "browser_suite", "status": "unverified", "detail": problem,
                        })
                elif (
                    screenshot_target is not None
                    and not is_desktop_http
                    and expected_suite_digest
                ):
                    failures.append("Browser suite disappeared during repair")
                    checks.append({
                        "name": "browser_suite", "status": "unverified", "detail": failures[-1],
                    })
                elif screenshot_target is not None and not is_desktop_http:
                    checks.append({
                        "name": "browser_suite", "status": "skipped",
                        "detail": "No independent browser suite configured",
                    })
                ran_http_boot = True
                with boot_log_path.open("w", encoding="utf-8") as log:
                    first = _boot_and_probe(
                        argv=command.argv,
                        workspace=workspace,
                        workspace_root=workspace_root,
                        data_dir=data_dir,
                        spec=spec,
                        kind=kind,
                        timeout=boot_timeout_seconds,
                        boot_index=1,
                        log=log,
                        screenshot_path=screenshot_target,
                        journey=journey,
                    )
                    checks.extend(first.checks)
                    failures.extend(first.failures)
                    if screenshot_target is not None:
                        screenshot_path = first.screenshot_path
                    data_after_boot_1 = _snapshot_data_dir(data_dir)
                    if first.ready and first.surface_ok:
                        second = _boot_and_probe(
                            argv=command.argv,
                            workspace=workspace,
                            workspace_root=workspace_root,
                            data_dir=data_dir,
                            spec=spec,
                            kind=kind,
                            timeout=boot_timeout_seconds,
                            boot_index=2,
                            log=log,
                            screenshot_path=screenshot_target if journey else None,
                            journey=journey,
                            verify_probe=first.persistence_probe,
                        )
                        checks.extend(second.checks)
                        failures.extend(second.failures)
                        if (
                            first.persistence_outcome == "failed"
                            and not delivery_passed
                            and _spec_requires_persistence(spec)
                        ):
                            persist_msg = (
                                "Restart persistence could not be verified: "
                                f"{first.persistence_detail}"
                            )
                            checks.append(
                                {
                                    "name": "restart-persistence",
                                    "status": "failed",
                                    "detail": persist_msg,
                                }
                            )
                            failures.append(persist_msg)
                        elif (
                            _spec_requires_persistence(spec)
                            and first.persistence_probe is None
                            and not delivery_passed
                            and not data_after_boot_1
                        ):
                            persist_msg = (
                                "GoalSpec requires restart persistence, but clean-dir boot "
                                "wrote no persistent state under DATA_DIR and no delivery "
                                "persistence check passed"
                            )
                            checks.append(
                                {
                                    "name": "restart-persistence",
                                    "status": "failed",
                                    "detail": persist_msg,
                                }
                            )
                            failures.append(persist_msg)
                        elif data_after_boot_1:
                            checks.append(
                                {
                                    "name": "data-dir-state",
                                    "status": "passed",
                                    "detail": (
                                        f"{len(data_after_boot_1)} persistent file(s) "
                                        "created under clean DATA_DIR and reused across restart"
                                    ),
                                }
                            )
                    else:
                        checks.append(
                            {
                                "name": "restart",
                                "status": "skipped",
                                "detail": (
                                    "first boot never became ready"
                                    if not first.ready
                                    else "first boot failed primary surface check"
                                ),
                            }
                        )
                if journey is not None and screenshot_target is not None:
                    checks.extend(journey.checks)
                    failed = any(c["status"] == "failed" for c in journey.checks)
                    if journey.problem:
                        failures.append(journey.problem)
                    status = "failed" if failed else (
                        "unverified" if journey.problem else (
                            "passed" if all(c["status"] == "passed" for c in journey.checks)
                            else "skipped"
                        )
                    )
                    checks.append({
                        "name": "browser_suite", "status": status,
                        "detail": journey.problem or f"sha256:{journey.digest}",
                    })
                    if journey.shot_hash is not None:
                        try:
                            actual = hashlib.sha256(screenshot_target.read_bytes()).hexdigest()
                        except OSError:
                            actual = ""
                        if actual == journey.shot_hash:
                            screenshot_path = str(screenshot_target)
                    if not screenshot_path and status != "skipped":
                        failures.append("Missing or changed browser evidence; re-run verification")
                    checks.append({
                        "name": "screenshot",
                        "status": "passed" if screenshot_path else (
                            "skipped" if status == "skipped" else "unverified"
                        ),
                        "detail": journey.shot_hash or "Browser screenshot unavailable",
                    })
        elif spec.deliverable_kind != DeliverableKind.DESKTOP:
            kind_label = spec.deliverable_kind.value if spec.deliverable_kind else "none"
            checks.append(
                {
                    "name": "http_boot",
                    "status": "skipped_non_http",
                    "detail": f"deliverable_kind={kind_label} has no HTTP surface",
                }
            )
    except (OSError, ValueError, RuntimeError, shutil.Error) as exc:
        failures.append(f"Could not verify the delivery from a clean directory: {exc}")
        checks.append({"name": "materialize", "status": "failed", "detail": str(exc)})
    finally:
        data_dir_ctx.cleanup()
        if sandbox is not None:
            remove_sandbox(sandbox)

    failures_tuple = tuple(failures)
    passed = not failures_tuple
    suite_digest = journey.digest if journey else None
    report_hash = _write_report(
        report_path=report_path,
        spec=spec,
        plan=plan,
        checks=checks,
        failures=list(failures_tuple),
        entrypoint=entrypoint,
        data_dir=data_dir,
        workspace=workspace if workspace is not None else workspace_root,
        delivery_receipt=receipt,
        browser_suite_sha256=suite_digest,
    )
    evidence_hashes = {"report": report_hash}
    if ran_http_boot and entrypoint is not None and boot_log_path.is_file():
        with boot_log_path.open("rb") as handle:
            evidence_hashes["boot_log"] = hashlib.file_digest(handle, "sha256").hexdigest()
    screenshot_sha256 = journey.shot_hash if journey and screenshot_path else None
    if screenshot_path and not journey:
        try:
            screenshot_sha256 = hashlib.sha256(Path(screenshot_path).read_bytes()).hexdigest()
        except OSError:
            screenshot_sha256 = None
    if journey is not None:
        # Preserve failed attempts before the next repair replaces the latest product files.
        try:
            _archive_verification_round(artifacts, evidence_hashes, screenshot_sha256)
        except (KeyError, ValueError, OSError):
            problem = "Could not archive the browser verification round"
            failures_tuple += (problem,)
            passed = False
            checks.append({"name": "artifact_integrity", "status": "unverified", "detail": problem})
    return ProductVerificationResult(
        passed=passed,
        summary=_summary(passed, failures_tuple, checks),
        failures=failures_tuple,
        report_path=str(report_path),
        boot_log_path=str(boot_log_path) if "boot_log" in evidence_hashes else None,
        screenshot_path=screenshot_path,
        checks=checks,
        screenshot_sha256=screenshot_sha256,
        evidence_hashes=evidence_hashes,
        browser_suite_sha256=suite_digest,
    )

"""Bounded static evidence for approved Node web stacks in a composed delivery."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from olympus.core.contracts import DesignSpec, TaskKind, TaskPlan

# Only affirmative choices count. Alternatives, rejected options and trade-offs
# are not requirements. Do not infer the stack from candidate code or README text.
_CHOICE = re.compile(
    r"(?<![\w@/-])(?P<name>Node\.js|Express(?:\.js)?|Vue(?:\.js)?|React(?:\.js)?|Vite)"
    r"(?:\s*[@v]?(?P<major>[0-9]{1,3})(?:\.\d+)*)?(?![a-zA-Z0-9_-])",
    re.I | re.ASCII,
)
_UNCERTAIN = re.compile(
    r"\b(?:not|no|without|avoid|optional|instead|or|could|may|replace|migrate|native|rejected)\b"
    r"|不使用|不采用|不用|不依赖|禁止|避免|移除|替代|备选|可选|考虑|例如|或|迁移|无需|放弃"
    r"|(?:vue|react)(?:\.js)?(?:\s*\d+)?\s*[/|]\s*(?:vue|react)",
    re.I | re.ASCII,
)
_USE = re.compile(
    r"使用|采用|基于|通过|技术栈|\b(?:use[sd]?|using|via|with|stack)\b", re.I | re.ASCII
)
_AS_PACKAGE = re.compile(rf"(?:{_USE.pattern}|[、+])[\s:：]*$", _USE.flags)
_EXCLUSION = re.compile(
    r"[（(]\s*(?:无需|不用|不使用|不依赖|\b(?:no|without|avoid)\b)\s*"
    r"(?!longer\b)[\w.-][^（）()\n]*[）)]", re.I,
)
_CLAUSE = re.compile(r"[。；;，\n]|\.\s+|,\s+(?=no\b|without\b|not\b)|(?=\bwithout\s+|无需)", re.I)
_EXTENSIONS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".vue")
_IMPORT = re.compile(
    r"""(?m)^[ \t]*(?:import\s+(?!type\b)(?:[^;'"\n]+\s+from\s*)?|"""
    r"""(?:(?:const|let|var)\s+[^=\n]+=\s*)?require\(\s*)['"]([^'"\n]+)['"]"""
)
_NODE_SCRIPT = re.compile(r"(?:node|tsx)\s+(?:--[\w-]+\s+)*([\w./-]+\.[cm]?[jt]s)")
_MODULE_SCRIPT = re.compile(r"""<script\b[^>]*\bsrc=["']([^"']+)["']""", re.I)
_PIN = re.compile(r"[~^=v]?(\d+)(?:\.(?:\d+|x|\*)){0,2}")


def _expected(design: DesignSpec, plan: TaskPlan) -> dict[str, str | None]:
    choices: dict[str, str | None] = {}
    texts = [design.architecture_summary]
    texts.extend(t.objective for t in plan.tasks if t.kind == TaskKind.IMPLEMENT)
    for index, text in enumerate(texts):
        # "(no Redis)" is independent. "(optional)" and "(or React)" qualify the choice.
        for clause in _CLAUSE.split(_EXCLUSION.sub(" ", text)):
            if _UNCERTAIN.search(clause):
                continue
            if index and not _USE.search(clause):
                continue
            for match in _CHOICE.finditer(clause):
                name = match["name"].lower().removesuffix(".js")
                if name == "node" and not match["major"]:
                    continue
                if name in ("react", "express") and match["name"] == name and not (
                    _AS_PACKAGE.search(clause[:match.start()]) or match["major"]
                ):
                    continue  # Common English verbs.
                if not choices.get(name):
                    choices[name] = match["major"]
    return choices


def _checked_path(root: Path, name: str | Path) -> Path:
    """Normalize relative imports one segment at a time without following links."""
    rel = Path(name)
    if rel.anchor:
        raise ValueError("invalid relative path")
    path = root
    for part in rel.parts:
        if part == "..":
            if path == root:
                raise ValueError("import escapes delivery")
            path = path.parent
            continue
        path /= part
        if path.is_symlink() or path.is_junction():
            raise ValueError("symlink")
    return path


def _read(root: Path, name: str, *, limit: int = 256 * 1024) -> str:
    """Read only bounded regular files below the snapshot, never following symlinks."""
    path = _checked_path(root, name)
    if not path.is_file():
        return ""
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("oversized stack input")
    return raw.decode("utf-8")


def _object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


def _module(root: Path, name: str) -> str | None:
    base = _checked_path(root, name).relative_to(root)
    if base.suffix:
        return base.as_posix() if base.suffix in _EXTENSIONS else None
    # Do not guess between competing resolutions in different bundlers.
    matches = [
        stem.with_suffix(ext)
        for stem in (base, base / "index") if stem.name
        for ext in _EXTENSIONS if _checked_path(root, stem.with_suffix(ext)).is_file()
    ]
    return matches[0].as_posix() if len(matches) == 1 else None


def _entry_imports(root: Path, script: str) -> set[str]:
    """Trace a small, static import graph. Dynamic imports alone cannot prove default use."""
    pending = [script]
    seen: set[str] = set()
    imports: set[str] = set()
    while pending and len(seen) < 24:
        current = _module(root, pending.pop())
        if current is None or current in seen:
            continue
        seen.add(current)
        source = re.sub(r"/\*.*?\*/", "", _read(root, current), flags=re.S)
        if current.endswith(".vue"):
            source = "\n".join(re.findall(r"<script\b[^>]*>(.*?)</script>", source, re.S))
        for ref in _IMPORT.findall(source):
            if ref.startswith(("./", "../")):
                if len(pending) + len(seen) < 24:
                    pending.append((Path(current).parent / ref).as_posix())
            else:
                imports.add(ref.split("/", 1)[0])
    return imports


def _default_imports(root: Path, scripts: dict[str, Any], entrypoint: str | None) -> set[str]:
    found: set[str] = set()
    start = str(scripts.get("start", "")) if entrypoint == "npm start" else entrypoint or ""
    server = _NODE_SCRIPT.fullmatch(start.strip())
    if server:
        found |= _entry_imports(root, server[1]) & {"express"}
    build = str(scripts.get("build", "")).strip()
    if re.fullmatch(r"vite\s+build(?:\s+[\w./=-]+)*", build):
        found.add("vite")
    elif builder := _NODE_SCRIPT.fullmatch(build):
        found |= _entry_imports(root, builder[1]) & {"vite"}
    html = _read(root, "index.html")
    for src in _MODULE_SCRIPT.findall(re.sub(r"<!--.*?-->", "", html, flags=re.S))[:6]:
        if re.fullmatch(r"/?[\w./-]+\.[cm]?[jt]sx?", src) and not src.startswith("//"):
            found |= _entry_imports(root, src.removeprefix("/")) & {"vue", "react"}
    return found


def _manifest_evidence(
    root: Path, expected: dict[str, str | None], entrypoint: str | None
) -> tuple[str, str]:
    raw = _read(root, "package.json")
    if not raw:
        return "unverified", "no root package.json to verify the default installation"
    manifest = _object(json.loads(raw))
    if "workspaces" in manifest or any(
        (root / sub / "package.json").is_file()
        for sub in ("client", "server", "frontend", "backend", "web")
        if not (root / sub).is_symlink()
    ):
        return "unverified", "workspace packages need separate dependency resolution"
    runtime = _object(manifest.get("dependencies", {}))
    deps = _object(manifest.get("devDependencies", {})) | runtime
    scripts = _object(manifest.get("scripts", {}))
    locked = None
    for filename in ("npm-shrinkwrap.json", "package-lock.json"):
        if _checked_path(root, filename).exists():
            lock = _object(json.loads(_read(root, filename, limit=4 * 1024 * 1024)))
            locked = _object(lock.get("packages"))
            break

    failures: list[str] = []
    gaps: list[str] = []
    for name, major in expected.items():
        if name == "node":
            engine = _object(manifest.get("engines", {})).get("node")
            pin = _PIN.fullmatch(str(engine))
            if not pin:
                gaps.append(f"cannot establish Node.js {major} from engines.node")
            elif pin[1] != major:
                failures.append(f"expected Node.js {major}, engines.node pins {pin[1]}")
            continue
        declared = (runtime if name == "express" else deps).get(name)
        if not declared:
            failures.append(f"{name} missing from default package.json dependencies")
            continue
        if not isinstance(declared, str) or ":" in declared:
            gaps.append(f"unresolved {name} dependency")
            continue
        versions = [declared]
        if locked is not None:
            package = locked.get(f"node_modules/{name}")
            if not package:
                failures.append(f"{name} absent from {filename}")
                continue
            entry = _object(package)
            if name == "express" and entry.get("dev") is True:
                failures.append(f"express is dev-only in {filename}")
            versions.append(str(entry.get("version", "")))
        if major:
            for version in versions:
                pin = _PIN.fullmatch(version)
                if pin and pin[1] != major:
                    failures.append(f"expected {name} {major}, found major {pin[1]}")
                    break
            if not _PIN.fullmatch(versions[-1]):
                gaps.append(f"cannot establish {name} major {major}")
    if failures:
        return "failed", ", ".join(failures)
    imports = _default_imports(root, scripts, entrypoint)
    missing = sorted(expected.keys() - imports - {"node"})
    if missing:
        gaps.append("no static evidence in start/build/index.html for " + ", ".join(missing))
    if gaps:
        return "unverified", ", ".join(gaps)
    return "passed", "static dependency, engine and entry checks match"


def technology_stack_check(
    workspace: Path, design: DesignSpec, plan: TaskPlan, *, entrypoint: str | None
) -> dict[str, str]:
    """Check the approved plan's design, never a stale or unrelated design snapshot."""
    name = "technology_stack"
    if (plan.design_id, plan.design_hash) != (design.design_id, design.content_hash):
        return {"name": name, "status": "unverified", "detail": "DesignSpec binding mismatch"}
    expected = _expected(design, plan)
    if not expected:
        return {"name": name, "status": "skipped", "detail": "No explicit supported Node stack"}
    labels = ", ".join(k + (f" {v}" if v else "") for k, v in sorted(expected.items()))
    try:
        status, reason = _manifest_evidence(workspace, expected, entrypoint)
    except (OSError, ValueError, RecursionError):
        status, reason = "unverified", "cannot safely read the manifest, lockfile or entry sources"
    return {"name": name, "status": status, "detail": f"Technology stack [{labels}]: {reason}"}

"""Secure storage, validation, SVG sanitization, and serving for custom project icons."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from olympus.core.contracts import ProjectIconSpec, utc_now
from olympus.session.attachments import AttachmentTooLargeError

MAX_PROJECT_ICON_BYTES = 512 * 1024  # 512 KiB
MAX_SVG_DEPTH = 64
MAX_SVG_ELEMENTS = 5000
PROJECT_ICONS_DIRNAME = "project-icons"

_SVG_NS = "http://www.w3.org/2000/svg"
_SAFE_SLUG_RE = re.compile(r"[^a-z0-9_-]+")
_SAFE_FILENAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}\.(?:png|jpg|jpeg|webp|svg)$")
_XML_DANGEROUS_DECL_RE = re.compile(
    r"<!\s*(?:doctype|entity|element|attlist|notation)\b|<\?\s*xml-stylesheet\b",
    re.IGNORECASE,
)
_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_CSS_URL_OPEN_RE = re.compile(r"url\s*\(", re.IGNORECASE)
_CSS_URL_RE = re.compile(r"url\s*\(([^)]*)\)", re.IGNORECASE)
_FRAGMENT_REF_RE = re.compile(r"^#[A-Za-z_][A-Za-z0-9_.:-]*$")

_MIME_BY_EXT: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
}

_FORBIDDEN_SVG_TAGS: frozenset[str] = frozenset(
    {
        "script",
        "foreignobject",
        "iframe",
        "object",
        "embed",
        "applet",
        "audio",
        "video",
        "canvas",
        "link",
        "meta",
        "base",
        "form",
        "input",
        "button",
        "textarea",
        "select",
        "a",
        "animate",
        "animatecolor",
        "set",
        "animatemotion",
        "animatetransform",
        "discard",
        "handler",
        "listener",
        "feimage",
        "image",
    }
)

_URL_BEARING_ATTRS: frozenset[str] = frozenset(
    {
        "href",
        "src",
        "action",
        "formaction",
        "poster",
        "data",
        "codebase",
    }
)


def _split_xml_name(raw_name: str) -> tuple[str, str]:
    if raw_name.startswith("{") and "}" in raw_name:
        ns, local = raw_name[1:].split("}", 1)
        return ns, local
    return "", raw_name


def _has_symlink_below(root: Path, target: Path) -> bool:
    """Return True if target or any ancestor strictly beneath root is a symlink."""
    cursor = target
    while True:
        if cursor.is_symlink():
            return True
        if cursor == root or cursor.parent == cursor:
            return False
        cursor = cursor.parent


def _validate_css_text(text: str, *, context: str) -> None:
    if "\\" in text:
        raise ValueError(f"CSS escape sequences in SVG {context} are not allowed.")
    stripped = _CSS_COMMENT_RE.sub("", text)
    if "/*" in stripped or "*/" in stripped:
        raise ValueError(f"Malformed CSS comment in SVG {context} is not allowed.")
    compact = re.sub(r"[\x00-\x20]+", "", stripped).lower()
    for bad in (
        "@import",
        "@namespace",
        "expression(",
        "image-set(",
        "javascript:",
        "vbscript:",
        "behavior:",
        "-moz-binding",
        "data:",
        "http://",
        "https://",
        "file:",
        "//",
    ):
        if bad in compact:
            raise ValueError(f"Unsafe SVG {context} content is not allowed.")
    url_opens = _CSS_URL_OPEN_RE.findall(stripped)
    url_matches = list(_CSS_URL_RE.finditer(stripped))
    if len(url_opens) != len(url_matches):
        raise ValueError(f"Malformed CSS url() in SVG {context} is not allowed.")
    for match in url_matches:
        inner = match.group(1).strip().strip("'\"")
        if not _FRAGMENT_REF_RE.match(inner):
            raise ValueError(f"External URL references in SVG {context} are not allowed.")


def _collect_element_text_iterative(root_elem: ET.Element) -> str:
    parts: list[str] = []
    stack: list[tuple[ET.Element, bool]] = [(root_elem, False)]
    while stack:
        elem, visited = stack.pop()
        if visited:
            if elem is not root_elem and elem.tail:
                parts.append(elem.tail)
            continue
        if elem.text:
            parts.append(elem.text)
        stack.append((elem, True))
        for child in reversed(list(elem)):
            stack.append((child, False))
    return "".join(parts)


def sanitize_svg_bytes(raw: bytes) -> bytes:
    """Strictly validate and re-serialize an SVG icon, blocking XSS, XXE, and external refs."""
    if not raw:
        raise ValueError("Icon file is empty.")
    if len(raw) > MAX_PROJECT_ICON_BYTES:
        raise AttachmentTooLargeError("Project icon exceeds maximum allowed size of 512 KB.")

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("SVG icon must be valid UTF-8 text.") from exc
    if text.startswith("\ufeff"):
        text = text[1:]

    if _XML_DANGEROUS_DECL_RE.search(text):
        raise ValueError("SVG icon must not contain DOCTYPE, ENTITY, or stylesheet directives.")

    try:
        root = ET.fromstring(text)
    except (ET.ParseError, RecursionError) as exc:
        raise ValueError("Invalid SVG XML document.") from exc

    root_ns, root_local = _split_xml_name(root.tag)
    if root_local.lower() != "svg" or root_ns not in ("", _SVG_NS):
        raise ValueError("SVG icon root element must be <svg>.")

    stack: list[tuple[ET.Element, int]] = [(root, 1)]
    element_count = 0
    while stack:
        elem, depth = stack.pop()
        if depth > MAX_SVG_DEPTH:
            raise ValueError(
                f"SVG nesting depth exceeds maximum allowed limit ({MAX_SVG_DEPTH})."
            )
        element_count += 1
        if element_count > MAX_SVG_ELEMENTS:
            raise ValueError(
                f"SVG element count exceeds maximum allowed limit ({MAX_SVG_ELEMENTS})."
            )

        ns, local = _split_xml_name(elem.tag)
        local_lower = local.lower()
        if ns not in ("", _SVG_NS):
            raise ValueError(f"Unsupported XML namespace in SVG: {ns}")
        if local_lower in _FORBIDDEN_SVG_TAGS:
            raise ValueError(f"Disallowed SVG element: <{local}>")

        if local_lower == "style":
            style_content = _collect_element_text_iterative(elem)
            _validate_css_text(style_content, context="<style>")

        for attr_name, attr_val in list(elem.attrib.items()):
            attr_ns, attr_local = _split_xml_name(attr_name)
            attr_local_lower = attr_local.lower()
            if attr_ns not in (
                "",
                _SVG_NS,
                "http://www.w3.org/1999/xlink",
                "http://www.w3.org/XML/1998/namespace",
            ):
                raise ValueError(f"Unsupported attribute namespace in SVG: {attr_ns}")
            if attr_local_lower.startswith("on"):
                raise ValueError(f"Disallowed SVG event handler attribute: {attr_local}")

            compact_val = re.sub(r"[\x00-\x20]+", "", attr_val).lower()
            if attr_local_lower in _URL_BEARING_ATTRS:
                stripped = attr_val.strip()
                if not _FRAGMENT_REF_RE.match(stripped):
                    raise ValueError(
                        f"External or unsafe URL reference in SVG attribute "
                        f"'{attr_local}' is not allowed."
                    )
                continue

            if attr_local_lower == "style":
                _validate_css_text(attr_val, context="style attribute")
                continue

            for bad in (
                "javascript:",
                "vbscript:",
                "data:",
                "http://",
                "https://",
                "file:",
                "//",
                "expression(",
                "@import",
            ):
                if bad in compact_val:
                    raise ValueError(
                        f"Unsafe value in SVG attribute '{attr_local}' is not allowed."
                    )
            for match in _CSS_URL_RE.finditer(attr_val):
                inner = match.group(1).strip().strip("'\"")
                if not _FRAGMENT_REF_RE.match(inner):
                    raise ValueError(
                        f"External URL reference in SVG attribute '{attr_local}' is not allowed."
                    )

        if root_ns == "" and ns == "":
            elem.tag = f"{{{_SVG_NS}}}{local}"

        for child in reversed(list(elem)):
            stack.append((child, depth + 1))

    ET.register_namespace("", _SVG_NS)
    try:
        serialized = bytes(ET.tostring(root, encoding="utf-8", xml_declaration=False))
    except RecursionError as exc:
        raise ValueError(
            f"SVG nesting depth exceeds maximum allowed limit ({MAX_SVG_DEPTH})."
        ) from exc
    if len(serialized) > MAX_PROJECT_ICON_BYTES:
        raise AttachmentTooLargeError("Sanitized SVG icon exceeds maximum allowed size of 512 KB.")
    return serialized


def validate_and_prepare_project_icon(raw: bytes) -> tuple[bytes, str, str]:
    """Validate uploaded icon bytes by magic header or strict SVG sanitization.

    Returns ``(clean_bytes, ext_without_dot, mime_type)``.
    """
    if not raw:
        raise ValueError("Project icon file is empty.")
    if len(raw) > MAX_PROJECT_ICON_BYTES:
        raise AttachmentTooLargeError("Project icon exceeds maximum allowed size of 512 KB.")

    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return raw, "png", "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return raw, "jpg", "image/jpeg"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return raw, "webp", "image/webp"

    head = raw[:512].lstrip(b"\xef\xbb\xbf \t\r\n")
    lower_head = head.lower()
    if lower_head.startswith((b"<svg", b"<?xml", b"<!--")) or b"<svg" in lower_head:
        clean_svg = sanitize_svg_bytes(raw)
        return clean_svg, "svg", "image/svg+xml"

    raise ValueError(
        "Unsupported project icon format. Upload a PNG, JPEG, WebP, or SVG image (max 512 KB)."
    )


def _safe_slug_prefix(slug: str) -> str:
    cleaned = _SAFE_SLUG_RE.sub("-", slug.strip().lower()).strip("-._")
    if not cleaned or not cleaned[0].isalnum():
        cleaned = f"proj-{cleaned}" if cleaned else "project"
    return cleaned[:48]


def _ensure_icons_dir(olympus_home: Path) -> Path:
    raw_dir = olympus_home.expanduser().resolve() / PROJECT_ICONS_DIRNAME
    if raw_dir.is_symlink():
        raise ValueError("Project icons storage directory must not be a symlink.")
    raw_dir.mkdir(parents=True, exist_ok=True)
    return raw_dir.resolve()


def save_custom_project_icon(
    olympus_home: Path,
    slug: str,
    raw: bytes,
) -> ProjectIconSpec:
    """Validate and atomically persist a custom project icon under <olympus_home>/project-icons/."""
    clean_bytes, ext, _mime = validate_and_prepare_project_icon(raw)
    slug_hash = hashlib.sha256(slug.encode("utf-8")).hexdigest()[:8]
    digest = hashlib.sha256(clean_bytes).hexdigest()[:12]
    filename = f"{_safe_slug_prefix(slug)}-{slug_hash}-{digest}.{ext}"
    icons_dir = _ensure_icons_dir(olympus_home)
    target = icons_dir / filename
    if _has_symlink_below(icons_dir, target):
        raise ValueError("Refusing to write project icon through a symlink.")

    fd, tmp_name = tempfile.mkstemp(prefix=".icon-", suffix=f".{ext}", dir=icons_dir)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(clean_bytes)
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    return ProjectIconSpec(
        kind="custom",
        filename=filename,
        version=digest,
        updated_at=utc_now(),
    )


def remove_custom_project_icon_file(olympus_home: Path, filename: str | None) -> None:
    """Best-effort safe deletion of a previously stored custom project icon file."""
    if not filename or ".." in filename or "/" in filename or "\\" in filename:
        return
    if not _SAFE_FILENAME_RE.match(filename):
        return
    raw_dir = olympus_home.expanduser().resolve() / PROJECT_ICONS_DIRNAME
    if not raw_dir.exists() or raw_dir.is_symlink():
        return
    icons_dir = raw_dir.resolve()
    candidate = icons_dir / filename
    if _has_symlink_below(icons_dir, candidate):
        return
    resolved = candidate.resolve(strict=False)
    if not resolved.is_relative_to(icons_dir):
        return
    resolved.unlink(missing_ok=True)


def read_custom_project_icon(
    olympus_home: Path,
    filename: str,
) -> tuple[bytes, str, dict[str, str]]:
    """Safely read a stored custom project icon and return (bytes, mime_type, headers)."""
    if (
        not filename
        or ".." in filename
        or "/" in filename
        or "\\" in filename
        or not _SAFE_FILENAME_RE.match(filename)
    ):
        raise FileNotFoundError("Invalid project icon filename.")

    raw_dir = olympus_home.expanduser().resolve() / PROJECT_ICONS_DIRNAME
    if not raw_dir.exists() or raw_dir.is_symlink():
        raise FileNotFoundError("Project icon directory not found.")
    icons_dir = raw_dir.resolve()
    candidate = icons_dir / filename
    if _has_symlink_below(icons_dir, candidate):
        raise FileNotFoundError("Project icon symlink access denied.")
    resolved = candidate.resolve(strict=False)
    if not resolved.is_relative_to(icons_dir) or not resolved.is_file():
        raise FileNotFoundError("Project icon file not found.")

    ext = resolved.suffix.lower()
    mime_type = _MIME_BY_EXT.get(ext)
    if mime_type is None:
        raise FileNotFoundError("Unsupported project icon extension.")

    data = resolved.read_bytes()
    headers = {
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=300",
        "Cross-Origin-Resource-Policy": "same-origin",
        "Content-Security-Policy": (
            "default-src 'none'; style-src 'unsafe-inline'; sandbox"
            if ext == ".svg"
            else "default-src 'none'; sandbox"
        ),
    }
    return data, mime_type, headers

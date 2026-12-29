"""Deterministic UI locale normalization and Argus/Verifier language-lock helpers.

Pure ``olympus.core`` foundation module with zero sibling-package or SDK imports.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal

UiLocale = Literal["zh", "en"]
SUPPORTED_LOCALES: tuple[UiLocale, UiLocale] = ("zh", "en")

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")

_LOCALE_ALIASES: dict[str, UiLocale] = {
    "zh": "zh",
    "zh-cn": "zh",
    "zh_cn": "zh",
    "zh-hans": "zh",
    "zh_hans": "zh",
    "zh-sg": "zh",
    "zh-tw": "zh",
    "zh-hk": "zh",
    "en": "en",
    "en-us": "en",
    "en_us": "en",
    "en-gb": "en",
    "en_gb": "en",
}

_INDEPENDENT_VERIFIER_FIELDS = (
    "`summary`, `items[].title`, `items[].observed`, `items[].unverified_reason`, "
    "`findings[].title`, `findings[].description`, `findings[].repro_steps`, "
    "`findings[].remediation_hint`"
)

_ARGUS_REVIEWER_FIELDS = "`summary`, `findings[].message`"


def normalize_locale(value: str | None) -> UiLocale | None:
    """Normalize an optional locale tag to ``'zh'`` or ``'en'``, else ``None``."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip().lower()
    if not cleaned:
        return None
    if cleaned in _LOCALE_ALIASES:
        return _LOCALE_ALIASES[cleaned]
    if cleaned.startswith(("zh-", "zh_")):
        return "zh"
    if cleaned.startswith(("en-", "en_")):
        return "en"
    return None


def contains_cjk(text: str | None) -> bool:
    """Return True when ``text`` contains any CJK Unified Ideograph character."""
    return bool(text and _CJK_RE.search(text))


def detect_target_locale(
    *,
    locale: str | None = None,
    text_samples: Sequence[str | None] = (),
) -> UiLocale:
    """Resolve target language: explicit ``locale`` > CJK scan of text samples > ``'en'``."""
    explicit = normalize_locale(locale)
    if explicit is not None:
        return explicit
    for sample in text_samples:
        if contains_cjk(sample):
            return "zh"
    return "en"


def build_verifier_language_directive(
    *,
    locale: str | None = None,
    text_samples: Sequence[str | None] = (),
    scope: Literal["independent_verifier", "argus_reviewer"] = "independent_verifier",
) -> str:
    """Build a deterministic LANGUAGE LOCK instruction for Argus / Independent Verifier prompts."""
    target = detect_target_locale(locale=locale, text_samples=text_samples)
    fields = (
        _INDEPENDENT_VERIFIER_FIELDS
        if scope == "independent_verifier"
        else _ARGUS_REVIEWER_FIELDS
    )
    ascii_keep = (
        "JSON keys, enum values (`status`, `severity`, `source`), file paths, "
        "code identifiers (functions/classes/symbols), shell commands, and established "
        "technical terms"
        if scope == "independent_verifier"
        else "JSON keys, enum values (`axis`, `severity`), `requirement_ref` IDs, file paths, "
        "code identifiers (functions/classes/symbols), `repro_command` shell commands, "
        "and established technical terms"
    )
    if target == "zh":
        return (
            f"LANGUAGE LOCK: Write ALL human-facing natural-language fields ({fields}) "
            f"strictly in Simplified Chinese (简体中文). Keep only {ascii_keep} in their "
            "original English/ASCII."
        )
    return (
        f"LANGUAGE LOCK: Write ALL human-facing natural-language fields ({fields}) "
        f"strictly in English. Keep {ascii_keep} in their original English/ASCII."
    )


def build_assistant_locale_hint(locale: str | None) -> str | None:
    """Return an optional Zeus/Hermes locale instruction only when ``locale`` is explicit."""
    target = normalize_locale(locale)
    if target is None:
        return None
    if target == "zh":
        return (
            "UI LOCALE PREFERENCE: The user's active UI locale is Simplified Chinese (简体中文). "
            "Unless the user explicitly requests another language, write user-facing responses "
            "in Simplified Chinese while keeping code identifiers, file paths, shell commands, "
            "and established technical terms in English/ASCII."
        )
    return (
        "UI LOCALE PREFERENCE: The user's active UI locale is English. "
        "Unless the user explicitly requests another language, write user-facing responses "
        "in English."
    )


def extract_locale_from_events(events: Sequence[Any]) -> tuple[UiLocale | None, list[str]]:
    """Extract persisted UI ``locale`` and fallback ``raw_input`` texts from run events."""
    found_locale: UiLocale | None = None
    raw_inputs: list[str] = []
    for event in reversed(events):
        event_type = getattr(event, "event_type", None)
        payload = getattr(event, "payload", None)
        if not isinstance(payload, Mapping):
            continue
        if event_type in ("session.started", "graph.input_recorded"):
            raw_in = payload.get("raw_input")
            if isinstance(raw_in, str) and raw_in.strip():
                raw_inputs.append(raw_in.strip())
        if event_type in (
            "session.started",
            "session.continued",
            "session.locale_updated",
            "graph.input_recorded",
        ) and found_locale is None:
            direct = normalize_locale(payload.get("locale"))
            if direct is not None:
                found_locale = direct
            else:
                metadata = payload.get("metadata")
                if isinstance(metadata, Mapping):
                    meta_loc = normalize_locale(metadata.get("locale"))
                    if meta_loc is not None:
                        found_locale = meta_loc
    return found_locale, raw_inputs


__all__ = [
    "SUPPORTED_LOCALES",
    "UiLocale",
    "build_assistant_locale_hint",
    "build_verifier_language_directive",
    "contains_cjk",
    "detect_target_locale",
    "extract_locale_from_events",
    "normalize_locale",
]

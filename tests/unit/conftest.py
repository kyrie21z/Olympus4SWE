"""Shared pytest fixtures for unit and Playwright browser tests."""

from __future__ import annotations

import contextlib
import importlib
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest


def _import_playwright() -> Any:
    if os.environ.get("OLYMPUS_REQUIRE_BROWSER_TESTS") == "1":
        return importlib.import_module("playwright.sync_api")
    return pytest.importorskip("playwright.sync_api")


@pytest.fixture(scope="module")
def _playwright_browser() -> Iterator[Any]:
    """Launch one headless Chromium process per browser test module per worker.

    Module scope keeps Chromium warm across all tests in a module (eliminating
    ~120 redundant launches) while cleanly closing ``sync_playwright()`` before
    modules such as ``test_web_product_journey_browser.py`` that invoke
    ``sync_playwright()`` internally via production code.
    """
    playwright = _import_playwright()
    with playwright.sync_playwright() as runtime:
        chrome_path = os.environ.get("CHROME_PATH")
        if chrome_path:
            launched = runtime.chromium.launch(executable_path=chrome_path)
        else:
            try:
                launched = runtime.chromium.launch()
            except playwright.Error:
                if os.environ.get("OLYMPUS_REQUIRE_BROWSER_TESTS") == "1":
                    raise
                existing = sorted(
                    Path.home().glob(".cache/ms-playwright/chromium-*/chrome-linux*/chrome")
                )
                if not existing:
                    raise
                launched = runtime.chromium.launch(executable_path=str(existing[-1]))
        try:
            yield launched
        finally:
            launched.close()


@pytest.fixture
def browser(_playwright_browser: Any) -> Iterator[Any]:
    """Yield the worker's Chromium instance and close all contexts opened by the test.

    In Playwright, ``browser.new_page()`` and ``browser.new_context()`` each create
    an isolated incognito ``BrowserContext`` (separate cookies, storage, and cache).
    Closing every context in teardown guarantees zero cross-test browser state leakage
    while avoiding per-test Chromium cold-start overhead.
    """
    existing_contexts = set(_playwright_browser.contexts)
    try:
        yield _playwright_browser
    finally:
        for ctx in list(_playwright_browser.contexts):
            if ctx not in existing_contexts:
                with contextlib.suppress(Exception):
                    ctx.close()

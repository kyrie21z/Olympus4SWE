"""Shared pytest fixtures for offline control-plane unit tests."""

from __future__ import annotations

import os
from collections.abc import Iterator, Sequence

import pytest

from olympus.harness.driver import (
    _is_external_driver_eligible,
    register_external_driver,
    unregister_external_driver,
)
from olympus.providers.base import LLMProvider
from tests.support.fake_driver import make_mock_provider_driver


def select_shard_items[T](
    items: Sequence[T],
    shard_index: int,
    shard_total: int,
) -> tuple[list[T], list[T]]:
    """Partition ``items`` deterministically by 1-indexed round-robin sharding.

    Round-robin interleaving distributes large test modules evenly across shards
    and forms an exact disjoint cover over ``1..shard_total``.
    """
    if shard_total < 1:
        raise ValueError(f"OLYMPUS_TEST_SHARD_TOTAL must be >= 1, got {shard_total}")
    if not (1 <= shard_index <= shard_total):
        raise ValueError(
            f"OLYMPUS_TEST_SHARD_INDEX must be within 1..{shard_total}, got {shard_index}"
        )
    selected: list[T] = []
    deselected: list[T] = []
    target_mod = shard_index - 1
    for pos, item in enumerate(items):
        if pos % shard_total == target_mod:
            selected.append(item)
        else:
            deselected.append(item)
    return selected, deselected


def pytest_collection_modifyitems(
    config: pytest.Config,
    items: list[pytest.Item],
) -> None:
    """Optional deterministic test-item sharding for CI matrix parallelism."""
    raw_index = os.environ.get("OLYMPUS_TEST_SHARD_INDEX")
    raw_total = os.environ.get("OLYMPUS_TEST_SHARD_TOTAL")
    if not raw_index and not raw_total:
        return
    if not raw_index or not raw_total:
        raise pytest.UsageError(
            "Both OLYMPUS_TEST_SHARD_INDEX and OLYMPUS_TEST_SHARD_TOTAL must be set together."
        )
    try:
        shard_index = int(raw_index)
        shard_total = int(raw_total)
    except ValueError as exc:
        raise pytest.UsageError(
            f"Invalid shard env vars: index={raw_index!r}, total={raw_total!r}"
        ) from exc
    if shard_total == 1 and shard_index == 1:
        return
    ordered = sorted(items, key=lambda item: item.nodeid)
    try:
        selected, deselected = select_shard_items(ordered, shard_index, shard_total)
    except ValueError as exc:
        raise pytest.UsageError(str(exc)) from exc
    items[:] = selected
    if deselected:
        config.hook.pytest_deselected(items=deselected)


def _is_mock_provider(provider: LLMProvider | None) -> bool:
    return provider is not None and not _is_external_driver_eligible(provider)


@pytest.fixture(autouse=True)
def _register_test_mock_driver(request: pytest.FixtureRequest) -> Iterator[None]:
    """Bind test-only ``MockProviderTestDriver`` for ``MockLLMProvider`` unit tests.

    Tests marked with ``@pytest.mark.real_driver_resolution`` opt out so they
    can exercise production ``auto`` resolution and failure modes unmodified.
    """
    if request.node.get_closest_marker("real_driver_resolution") is not None:
        yield
        return
    register_external_driver(
        "test_mock",
        make_mock_provider_driver,
        is_available=_is_mock_provider,
    )
    try:
        yield
    finally:
        unregister_external_driver("test_mock")

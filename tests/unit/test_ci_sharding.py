"""Unit tests for deterministic CI test sharding and JUnit verification gates."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.conftest import select_shard_items
from tests.support.ci_junit import main as junit_main
from tests.support.ci_junit import verify_junit_report


@pytest.mark.parametrize("shard_total", [1, 2, 3, 4, 7])
def test_select_shard_items_forms_exact_disjoint_cover(shard_total: int) -> None:
    items = [f"tests/unit/test_mod_{i // 10}.py::test_case_{i:03d}" for i in range(129)]
    seen: list[str] = []
    sizes: list[int] = []
    for idx in range(1, shard_total + 1):
        selected, deselected = select_shard_items(items, idx, shard_total)
        assert len(selected) + len(deselected) == len(items)
        assert set(selected).isdisjoint(deselected)
        seen.extend(selected)
        sizes.append(len(selected))
    assert sorted(seen) == sorted(items)
    assert len(seen) == len(set(seen)) == len(items)
    assert max(sizes) - min(sizes) <= 1


def test_select_shard_items_balances_single_large_file() -> None:
    items = [f"tests/unit/test_big_browser.py::test_{i:02d}" for i in range(80)]
    counts = [len(select_shard_items(items, idx, 4)[0]) for idx in range(1, 5)]
    assert counts == [20, 20, 20, 20]


def test_select_shard_items_rejects_out_of_bounds_args() -> None:
    with pytest.raises(ValueError, match="OLYMPUS_TEST_SHARD_TOTAL"):
        select_shard_items(["a"], 1, 0)
    with pytest.raises(ValueError, match="OLYMPUS_TEST_SHARD_INDEX"):
        select_shard_items(["a"], 0, 2)
    with pytest.raises(ValueError, match="OLYMPUS_TEST_SHARD_INDEX"):
        select_shard_items(["a"], 3, 2)


def test_verify_junit_report_passes_and_rejects_skips_or_empty(tmp_path: Path) -> None:
    ok_xml = tmp_path / "ok.xml"
    ok_xml.write_text(
        '<testsuites><testsuite tests="33" failures="0" errors="0" skipped="0"/></testsuites>',
        encoding="utf-8",
    )
    summary = verify_junit_report(ok_xml, suite_name="browser-1", min_executed=1)
    assert summary.executed == 33
    assert summary.passed == 33
    assert summary.skipped == 0
    assert junit_main([str(ok_xml), "--suite", "browser-1"]) == 0

    skip_xml = tmp_path / "skip.xml"
    skip_xml.write_text(
        '<testsuite tests="10" failures="0" errors="0" skipped="1"/>',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="silently skipped"):
        verify_junit_report(skip_xml, suite_name="check")
    assert junit_main([str(skip_xml), "--suite", "check"]) == 1

    empty_xml = tmp_path / "empty.xml"
    empty_xml.write_text(
        '<testsuite tests="0" failures="0" errors="0" skipped="0"/>',
        encoding="utf-8",
    )
    assert junit_main([str(empty_xml), "--suite", "check"]) == 1
    assert junit_main([str(tmp_path / "missing.xml"), "--suite", "check"]) == 1

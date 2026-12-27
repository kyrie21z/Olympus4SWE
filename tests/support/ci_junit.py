"""Shared JUnit XML verification gate for CI test suites and shards."""

from __future__ import annotations

import argparse
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class JUnitSummary:
    tests: int
    executed: int
    passed: int
    failed: int
    errors: int
    skipped: int


def parse_junit_report(report_path: Path) -> JUnitSummary:
    if not report_path.exists():
        raise FileNotFoundError(f"missing JUnit report: {report_path}")
    root = ET.parse(report_path).getroot()
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    if not suites:
        raise ValueError(f"JUnit report has no testsuite: {report_path}")
    tests = sum(int(s.get("tests", "0")) for s in suites)
    skipped = sum(int(s.get("skipped", "0")) for s in suites)
    errors = sum(int(s.get("errors", "0")) for s in suites)
    failures = sum(int(s.get("failures", "0")) for s in suites)
    executed = max(0, tests - skipped - errors)
    passed = max(0, executed - failures)
    return JUnitSummary(
        tests=tests,
        executed=executed,
        passed=passed,
        failed=failures,
        errors=errors,
        skipped=skipped,
    )


def verify_junit_report(
    report_path: Path,
    *,
    suite_name: str,
    min_executed: int = 1,
) -> JUnitSummary:
    summary = parse_junit_report(report_path)
    print(
        f"[{suite_name}] executed={summary.executed} passed={summary.passed} "
        f"failed={summary.failed} errors={summary.errors} skipped={summary.skipped}"
    )
    if summary.tests == 0 or summary.executed < min_executed or summary.skipped > 0:
        raise ValueError(
            f"{suite_name} suite executed too few tests or silently skipped tests: {summary}"
        )
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify pytest JUnit XML gate.")
    parser.add_argument("report", type=Path, help="Path to JUnit XML file.")
    parser.add_argument("--suite", required=True, help="Human-readable suite label.")
    parser.add_argument(
        "--min-executed",
        type=int,
        default=1,
        help="Minimum number of executed tests required (default: 1).",
    )
    args = parser.parse_args(argv)
    try:
        verify_junit_report(args.report, suite_name=args.suite, min_executed=args.min_executed)
    except (FileNotFoundError, ValueError, ET.ParseError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

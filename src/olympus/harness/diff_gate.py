"""Deterministic post-flight Diff Gate enforcing a task's sandbox write boundary.

The gate inspects every sandbox path the worker mutated during its turn (tracked
edits, renames, deletions, and untracked files), then evaluates each relative path
with the shared :class:`~olympus.tools.aci.WorkspacePolicy` matcher. Violations are
reported — never auto-reverted or silently dropped — so Stage 2 can requeue or
block the attempt with the exact offending paths.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from olympus.harness.worktree import (
    SandboxBaseline,
    SandboxHandle,
    collect_sandbox_changes,
)
from olympus.tools.aci import WorkspacePolicy

FORBIDDEN_REASON = "forbidden"
OUTSIDE_SCOPE_REASON = "outside_write_scope"
SYMLINK_ESCAPE_REASON = "symlink_escape"


@dataclass(frozen=True)
class DiffGateViolation:
    path: str
    reason: str
    matched_pattern: str | None = None


@dataclass(frozen=True)
class DiffGateResult:
    changed_paths: tuple[str, ...]
    violations: tuple[DiffGateViolation, ...]
    allowed_write_scope: tuple[str, ...]
    forbidden_globs: tuple[str, ...]
    advisory_out_of_scope: tuple[str, ...] = ()
    strict_scope: bool = True

    @property
    def rejected(self) -> bool:
        return bool(self.violations)

    def rejection_message(self) -> str:
        """Build an actionable ``last_error`` naming every offending relative path."""
        lines = [
            f"Diff Gate rejected the attempt: {len(self.violations)} changed path(s) "
            "violate the task sandbox scope.",
            f"Allowed write_scope: {json.dumps(list(self.allowed_write_scope))}",
            f"Forbidden globs: {json.dumps(list(self.forbidden_globs))}",
            "Violating paths:",
        ]
        for violation in self.violations:
            if violation.reason == FORBIDDEN_REASON:
                detail = f"forbidden: matches {violation.matched_pattern!r}"
            elif violation.reason == SYMLINK_ESCAPE_REASON:
                detail = (
                    "escaping symlink targeting forbidden/outside path "
                    f"({violation.matched_pattern!r})"
                )
            else:
                detail = "outside authorized write_scope"
            lines.append(f"- {violation.path} ({detail})")
        if self.advisory_out_of_scope:
            lines.append(
                "Advisory out-of-declared-scope paths (non-blocking): "
                f"{json.dumps(list(self.advisory_out_of_scope))}"
            )
        lines.append(
            "No changes were reverted. Move these paths back inside the authorized scope "
            "or request a scope change, then retry."
        )
        return "\n".join(lines)


def evaluate_sandbox_changes(
    changed_paths: Sequence[str],
    *,
    allowed_write_scope: Sequence[str],
    forbidden_globs: Sequence[str],
    strict_scope: bool = True,
) -> DiffGateResult:
    """Classify each changed relative path using the shared WorkspacePolicy matcher.

    ``forbidden_globs`` are always hard violations. Paths outside ``allowed_write_scope``
    are hard violations under ``strict_scope=True`` (concurrent waves) and advisory audit
    metadata under ``strict_scope=False`` (single-task/serial execution).
    """
    policy = WorkspacePolicy(
        allowed_write_scope=allowed_write_scope,
        forbidden_write_scope=forbidden_globs,
    )
    violations: list[DiffGateViolation] = []
    advisory: list[str] = []
    for rel in sorted(set(changed_paths)):
        matched = policy.forbidden_match(rel)
        if matched is not None:
            violations.append(
                DiffGateViolation(
                    path=rel,
                    reason=FORBIDDEN_REASON,
                    matched_pattern=matched,
                )
            )
        elif not policy.allows_relative_path(rel):
            if strict_scope:
                violations.append(DiffGateViolation(path=rel, reason=OUTSIDE_SCOPE_REASON))
            else:
                advisory.append(rel)
    return DiffGateResult(
        changed_paths=tuple(changed_paths),
        violations=tuple(violations),
        allowed_write_scope=tuple(allowed_write_scope),
        forbidden_globs=tuple(forbidden_globs),
        advisory_out_of_scope=tuple(advisory),
        strict_scope=strict_scope,
    )


def detect_escaping_symlinks(
    workspace_root: Path,
    changed_paths: Sequence[str],
    *,
    forbidden_abs_paths: Sequence[str] = (),
) -> list[DiffGateViolation]:
    """Reject any mutated symlink whose resolved target escapes the sandbox or hits masked paths."""
    ws_resolved = workspace_root.resolve()
    masked_resolved = [Path(p).expanduser().resolve() for p in forbidden_abs_paths if p]
    violations: list[DiffGateViolation] = []
    for rel in sorted(set(changed_paths)):
        candidate = workspace_root / rel
        if not candidate.is_symlink():
            continue
        try:
            raw_target = os.readlink(candidate)
            target_path = Path(raw_target)
            if not target_path.is_absolute():
                target_path = candidate.parent / target_path
            resolved_target = target_path.resolve()
        except OSError as exc:
            violations.append(
                DiffGateViolation(
                    path=rel,
                    reason=SYMLINK_ESCAPE_REASON,
                    matched_pattern=f"unresolvable symlink: {exc}",
                )
            )
            continue

        for masked in masked_resolved:
            if resolved_target == masked or masked in resolved_target.parents:
                violations.append(
                    DiffGateViolation(
                        path=rel,
                        reason=SYMLINK_ESCAPE_REASON,
                        matched_pattern=str(masked),
                    )
                )
                break
        else:
            if resolved_target != ws_resolved and ws_resolved not in resolved_target.parents:
                violations.append(
                    DiffGateViolation(
                        path=rel,
                        reason=SYMLINK_ESCAPE_REASON,
                        matched_pattern=str(resolved_target),
                    )
                )
    return violations


def run_diff_gate(
    handle: SandboxHandle,
    baseline: SandboxBaseline,
    *,
    allowed_write_scope: Sequence[str],
    forbidden_globs: Sequence[str],
    strict_scope: bool = True,
    forbidden_abs_paths: Sequence[str] = (),
    check_escaping_symlinks: bool = False,
) -> DiffGateResult:
    """Collect worker mutations in the sandbox and evaluate them against its scope."""
    changed = collect_sandbox_changes(handle, baseline)
    result = evaluate_sandbox_changes(
        changed,
        allowed_write_scope=allowed_write_scope,
        forbidden_globs=forbidden_globs,
        strict_scope=strict_scope,
    )
    if not check_escaping_symlinks and not forbidden_abs_paths:
        return result
    symlink_violations = detect_escaping_symlinks(
        handle.workspace_path,
        changed,
        forbidden_abs_paths=forbidden_abs_paths,
    )
    if not symlink_violations:
        return result
    existing_keys = {(v.path, v.reason) for v in result.violations}
    merged = list(result.violations)
    for violation in symlink_violations:
        if (violation.path, violation.reason) not in existing_keys:
            merged.append(violation)
    return DiffGateResult(
        changed_paths=result.changed_paths,
        violations=tuple(merged),
        allowed_write_scope=result.allowed_write_scope,
        forbidden_globs=result.forbidden_globs,
        advisory_out_of_scope=result.advisory_out_of_scope,
        strict_scope=result.strict_scope,
    )


_TEST_DIR_SEGMENTS: frozenset[str] = frozenset({"tests", "test", "__tests__"})
_TEST_SKIP_PATTERN = re.compile(
    r"(?:@pytest\.mark\.(?:skip|skipif|xfail)\b|@unittest\.skip\w*\b|"
    r"\bpytest\.(?:skip|xfail)\s*\(|\b(?:it|test|describe)\.skip\s*\(|"
    r"\bx(?:it|test|describe)\s*\(|\bt\.Skip(?:f|Now)?\s*\()",
    re.IGNORECASE,
)
_TEST_ASSERTION_PATTERN = re.compile(
    r"(?:\bassert\b|\bassert\w+\s*\(|\bexpect\s*\(|\btoBe\w*\s*\(|\btoEqual\s*\(|"
    r"\btoMatch\w*\s*\(|\btoThrow\w*\s*\(|\bpytest\.raises\s*\(|\bshould\b|"
    r"\brequire\.\w+\s*\()",
)
_TEST_CASE_DEF_PATTERN = re.compile(
    r"(?:^\s*(?:async\s+)?def\s+test_\w+|\b(?:it|test|describe)\s*\(\s*['\"`])"
)


@dataclass(frozen=True)
class TestDiffAuditEntry:
    """Compact deterministic summary of mutations to an existing test file."""

    file: str
    change_kind: Literal["modified", "deleted", "renamed"]
    removed_lines: tuple[str, ...]
    added_lines: tuple[str, ...]
    suspicious_signals: tuple[str, ...] = ()

    def to_payload(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "change_kind": self.change_kind,
            "removed_lines": list(self.removed_lines),
            "added_lines": list(self.added_lines),
            "suspicious_signals": list(self.suspicious_signals),
        }


@dataclass(frozen=True)
class TestDiffAuditResult:
    """Deterministic audit of existing test mutations relative to ``base_ref``."""

    base_ref: str
    entries: tuple[TestDiffAuditEntry, ...]
    total_modified_test_files: int
    total_removed_lines: int
    total_added_lines: int
    truncated: bool = False

    @property
    def has_existing_test_mutations(self) -> bool:
        return bool(self.entries)

    def to_payload(self) -> dict[str, Any]:
        return {
            "base_ref": self.base_ref,
            "has_existing_test_mutations": self.has_existing_test_mutations,
            "total_modified_test_files": self.total_modified_test_files,
            "total_removed_lines": self.total_removed_lines,
            "total_added_lines": self.total_added_lines,
            "truncated": self.truncated,
            "entries": [entry.to_payload() for entry in self.entries],
        }


def is_test_file_path(rel_path: str) -> bool:
    """Return True when ``rel_path`` points to a repository test file."""
    normalized = rel_path.replace("\\", "/").lstrip("./")
    if not normalized:
        return False
    parts = [part for part in normalized.split("/") if part]
    if not parts:
        return False
    lower_dirs = {segment.lower() for segment in parts[:-1]}
    if lower_dirs & _TEST_DIR_SEGMENTS:
        return True
    name = parts[-1].lower()
    if name.startswith("test_") and name.endswith(".py"):
        return True
    if name.endswith(("_test.py", "_test.go", "_test.rs")):
        return True
    return ".test." in name or ".spec." in name


def _parse_existing_test_diff_hunks(
    diff_text: str,
    *,
    change_kind: Literal["modified", "deleted", "renamed"],
    max_lines: int,
    max_line_chars: int,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], bool]:
    """Extract removed/added lines from hunks that mutate or skip existing tests.

    Purely additive hunks (0 non-blank removed lines and no skip-marker additions)
    are ignored so adding new test cases never triggers a false alarm.
    """
    hunks: list[tuple[list[str], list[str]]] = []
    cur_removed: list[str] = []
    cur_added: list[str] = []
    in_hunk = False

    def _flush() -> None:
        if cur_removed or cur_added:
            hunks.append((list(cur_removed), list(cur_added)))
            cur_removed.clear()
            cur_added.clear()

    for raw_line in diff_text.splitlines():
        if raw_line.startswith("@@"):
            _flush()
            in_hunk = True
            continue
        if not in_hunk:
            continue
        if raw_line.startswith("--- ") or raw_line.startswith("+++ "):
            continue
        if raw_line.startswith("-"):
            cur_removed.append(raw_line[1:])
        elif raw_line.startswith("+"):
            cur_added.append(raw_line[1:])
    _flush()

    kept_removed: list[str] = []
    kept_added: list[str] = []
    signals: list[str] = []
    if change_kind == "deleted":
        signals.append("test_file_deleted")

    for h_rem, h_add in hunks:
        non_blank_rem = [line.strip() for line in h_rem if line.strip()]
        non_blank_add = [line.strip() for line in h_add if line.strip()]
        has_skip_added = any(_TEST_SKIP_PATTERN.search(line) for line in non_blank_add)
        if not non_blank_rem and not has_skip_added:
            continue
        if has_skip_added and "skip_marker_added" not in signals:
            signals.append("skip_marker_added")
        if (
            any(_TEST_ASSERTION_PATTERN.search(line) for line in non_blank_rem)
            and "assertion_removed_or_modified" not in signals
        ):
            signals.append("assertion_removed_or_modified")
        if (
            any(_TEST_CASE_DEF_PATTERN.search(line) for line in non_blank_rem)
            and "test_case_removed" not in signals
        ):
            signals.append("test_case_removed")
        kept_removed.extend(non_blank_rem)
        kept_added.extend(non_blank_add)

    truncated = len(kept_removed) > max_lines or len(kept_added) > max_lines
    removed_slice = tuple(line[:max_line_chars] for line in kept_removed[:max_lines])
    added_slice = tuple(line[:max_line_chars] for line in kept_added[:max_lines])
    return removed_slice, added_slice, tuple(signals), truncated


def extract_test_diff_audit(
    workspace_path: Path | str,
    base_ref: str | None = "HEAD",
    *,
    max_files: int = 20,
    max_lines_per_file: int = 25,
    max_line_chars: int = 200,
) -> TestDiffAuditResult:
    """Deterministically audit modified or deleted existing test files since ``base_ref``.

    Purely newly added test files (``A``) and purely additive hunks (new test cases with
    no removed lines and no skip markers) are excluded. Only mutations/deletions of
    existing test logic/assertions or skip-marker injections are reported for Independent
    Verifier (Argus) review against the latest frozen ``GoalSpec``.
    """
    ws = Path(workspace_path).expanduser().resolve()
    ref = (base_ref or "HEAD").strip() or "HEAD"
    empty = TestDiffAuditResult(
        base_ref=ref,
        entries=(),
        total_modified_test_files=0,
        total_removed_lines=0,
        total_added_lines=0,
        truncated=False,
    )
    if not ws.is_dir():
        return empty

    try:
        name_status_proc = subprocess.run(
            ["git", "-C", str(ws), "diff", "--name-status", "--find-renames", ref],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return empty
    if name_status_proc.returncode != 0:
        return empty

    candidates: list[tuple[Literal["modified", "deleted", "renamed"], str, str | None]] = []
    for raw_line in name_status_proc.stdout.splitlines():
        if not raw_line.strip():
            continue
        parts = raw_line.split("\t")
        if len(parts) < 2:
            continue
        status_code = parts[0].strip()
        if status_code.startswith("A"):
            # Purely newly added test files never alarm.
            continue
        if status_code.startswith("D"):
            path = parts[1].strip()
            if is_test_file_path(path):
                candidates.append(("deleted", path, None))
        elif status_code.startswith("R") and len(parts) >= 3:
            old_path = parts[1].strip()
            new_path = parts[2].strip()
            if is_test_file_path(old_path) or is_test_file_path(new_path):
                candidates.append(("renamed", new_path, old_path))
        elif status_code[:1] in {"M", "T", "U"}:
            path = parts[1].strip()
            if is_test_file_path(path):
                candidates.append(("modified", path, None))

    if not candidates:
        return empty

    entries: list[TestDiffAuditEntry] = []
    truncated = False
    total_removed = 0
    total_added = 0

    for change_kind, rel_path, prev_path in candidates:
        if len(entries) >= max_files:
            truncated = True
            break
        diff_paths = [prev_path, rel_path] if prev_path else [rel_path]
        try:
            diff_proc = subprocess.run(
                [
                    "git",
                    "-C",
                    str(ws),
                    "diff",
                    "--no-color",
                    "-U0",
                    ref,
                    "--",
                    *diff_paths,
                ],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if diff_proc.returncode != 0:
            continue
        removed, added, signals, entry_truncated = _parse_existing_test_diff_hunks(
            diff_proc.stdout,
            change_kind=change_kind,
            max_lines=max_lines_per_file,
            max_line_chars=max_line_chars,
        )
        renamed_out_of_suite = (
            change_kind == "renamed"
            and prev_path is not None
            and is_test_file_path(prev_path)
            and not is_test_file_path(rel_path)
        )
        if renamed_out_of_suite and "test_file_renamed_out_of_suite" not in signals:
            signals = (*signals, "test_file_renamed_out_of_suite")
            if not removed:
                marker = f"renamed_out_of_test_suite: {prev_path} -> {rel_path}"
                removed = (marker[:max_line_chars],)
        if change_kind != "deleted" and not removed and not signals:
            continue
        if entry_truncated:
            truncated = True
        total_removed += len(removed)
        total_added += len(added)
        entries.append(
            TestDiffAuditEntry(
                file=rel_path,
                change_kind=change_kind,
                removed_lines=removed,
                added_lines=added,
                suspicious_signals=signals,
            )
        )

    return TestDiffAuditResult(
        base_ref=ref,
        entries=tuple(entries),
        total_modified_test_files=len(entries),
        total_removed_lines=total_removed,
        total_added_lines=total_added,
        truncated=truncated,
    )

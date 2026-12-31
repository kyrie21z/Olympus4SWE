"""Pure read-only Git working tree diff collector for registered Olympus projects.

All Git invocations are strictly read-only ``subprocess.run`` calls with ``shell=False``
and bounded timeouts. Relative paths are verified against the canonical project root so
symlinks or traversal segments can never read or expose files outside ``root_path``.
"""

from __future__ import annotations

import os
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from olympus.web.zeus_schemas import (
    GitDiffFileStatus,
    ProjectGitDiffFileView,
    ProjectGitDiffResponse,
)

MAX_FILES = 200
MAX_FILE_DIFF_BYTES = 64 * 1024
MAX_TOTAL_DIFF_BYTES = 512 * 1024
BINARY_SNIFF_BYTES = 8 * 1024
GIT_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True)
class _PorcelainEntry:
    index_code: str
    worktree_code: str
    path: str
    old_path: str | None = None


def _run_git(root_path: Path, args: list[str]) -> subprocess.CompletedProcess[bytes] | None:
    try:
        return subprocess.run(
            ["git", "-C", str(root_path), *args],
            capture_output=True,
            text=False,
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _parse_porcelain_z(raw: bytes) -> list[_PorcelainEntry]:
    if not raw:
        return []
    tokens = raw.split(b"\x00")
    entries: list[_PorcelainEntry] = []
    idx = 0
    total = len(tokens)
    while idx < total:
        token = tokens[idx]
        if not token:
            idx += 1
            continue
        if len(token) < 4 or token[2:3] != b" ":
            idx += 1
            continue
        index_code = chr(token[0])
        worktree_code = chr(token[1])
        path_str = token[3:].decode("utf-8", errors="replace")
        old_path: str | None = None
        if index_code in ("R", "C") or worktree_code in ("R", "C"):
            if idx + 1 < total and tokens[idx + 1]:
                old_path = tokens[idx + 1].decode("utf-8", errors="replace")
            idx += 2
        else:
            idx += 1
        if index_code == "!" and worktree_code == "!":
            continue
        entries.append(
            _PorcelainEntry(
                index_code=index_code,
                worktree_code=worktree_code,
                path=path_str,
                old_path=old_path,
            )
        )
    return entries


def _classify_status(index_code: str, worktree_code: str) -> tuple[GitDiffFileStatus, bool, bool]:
    if (
        index_code == "U"
        or worktree_code == "U"
        or (index_code, worktree_code) in {("A", "A"), ("D", "D")}
    ):
        return (
            "unmerged",
            index_code not in (" ", "?"),
            worktree_code not in (" ", "?"),
        )
    if index_code == "?" and worktree_code == "?":
        return ("untracked", False, True)
    staged = index_code not in (" ", "?")
    unstaged = worktree_code not in (" ", "?")
    if index_code == "R" or worktree_code == "R":
        return ("renamed", staged, unstaged)
    if index_code == "C" or worktree_code == "C":
        return ("copied", staged, unstaged)
    if index_code == "D" or worktree_code == "D":
        return ("deleted", staged, unstaged)
    if index_code == "A" or worktree_code == "A":
        return ("added", staged, unstaged)
    return ("modified", staged, unstaged)


def _normalize_safe_rel_path(
    raw_rel: str,
    *,
    root_path: Path,
    toplevel: Path,
) -> tuple[str, Path] | None:
    """Validate and normalize a git-reported path so it stays strictly inside ``root_path``."""
    if not raw_rel or "\x00" in raw_rel:
        return None
    if "\\" in raw_rel:
        raw_rel = raw_rel.replace("\\", "/")
    posix = PurePosixPath(raw_rel)
    if posix.is_absolute() or raw_rel.startswith("/"):
        return None
    parts = [part for part in posix.parts if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        return None

    # Git porcelain paths are relative to the repository toplevel; re-anchor to root_path
    # when the registered project sits in a subdirectory of a larger git repository.
    if toplevel != root_path:
        raw_candidate = toplevel.joinpath(*parts)
        try:
            rel_to_root = raw_candidate.relative_to(root_path)
        except ValueError:
            return None
        parts = [part for part in rel_to_root.parts if part not in ("", ".")]
        if not parts or any(part == ".." for part in parts):
            return None

    current = root_path
    for part in parts:
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            # Missing component (e.g. deleted tracked file) — parent prefixes were already verified.
            continue
        except OSError:
            return None
        if stat.S_ISLNK(st.st_mode):
            try:
                resolved = current.resolve(strict=False)
            except OSError:
                return None
            if not resolved.is_relative_to(root_path):
                return None
        else:
            try:
                resolved = current.resolve(strict=False)
            except OSError:
                return None
            if not resolved.is_relative_to(root_path):
                return None

    return "/".join(parts), root_path.joinpath(*parts)


def _is_git_diff_binary(raw_bytes: bytes) -> bool:
    if not raw_bytes:
        return False
    if b"\x00" in raw_bytes[:BINARY_SNIFF_BYTES]:
        return True
    in_hunk = False
    for raw_line in raw_bytes.splitlines():
        if raw_line.startswith(b"diff --git "):
            in_hunk = False
            continue
        if raw_line.startswith(b"@@ "):
            in_hunk = True
            continue
        if not in_hunk and (
            (raw_line.startswith(b"Binary files ") and raw_line.endswith(b" differ"))
            or raw_line == b"GIT binary patch"
        ):
            return True
    return False


def _count_diff_changes(diff_text: str) -> tuple[int, int]:
    additions = 0
    deletions = 0
    in_hunk = False
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            in_hunk = False
            continue
        if line.startswith("@@ "):
            in_hunk = True
            continue
        if not in_hunk:
            continue
        if line.startswith("+") and not line.startswith("+++ "):
            additions += 1
        elif line.startswith("-") and not line.startswith("--- "):
            deletions += 1
    return additions, deletions


def _truncate_utf8_diff(diff_text: str, max_bytes: int) -> tuple[str, bool]:
    encoded = diff_text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return diff_text, False
    if max_bytes <= 0:
        return "", True
    sliced = encoded[:max_bytes]
    # Trim incomplete trailing UTF-8 sequence cleanly.
    text = sliced.decode("utf-8", errors="ignore")
    last_nl = text.rfind("\n")
    if last_nl > 0:
        text = text[: last_nl + 1]
    return text, True


def _synthesize_untracked_diff(
    rel_path: str,
    candidate: Path,
    *,
    max_bytes: int,
) -> tuple[bool, str, int, bool] | None:
    """Safely inspect an untracked file and synthesize a bounded unified diff.

    Returns ``(is_binary, diff_text, additions, truncated)`` or ``None`` if the path is not
    a safe regular file (e.g. symlink, FIFO, socket, or unreadable).
    """
    try:
        lst = os.lstat(candidate)
    except OSError:
        return None
    if not stat.S_ISREG(lst.st_mode):
        return None

    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(candidate, open_flags)
    except OSError:
        return None

    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            return None
        head = os.read(fd, BINARY_SNIFF_BYTES)
        if b"\x00" in head:
            return (True, "", 0, False)

        if max_bytes <= 0:
            return (False, "", 0, True)

        # Read enough bytes to synthesize up to max_bytes of diff without loading huge files.
        read_limit = max_bytes + 1
        chunks = [head]
        read_so_far = len(head)
        while read_so_far < read_limit:
            chunk = os.read(fd, min(16384, read_limit - read_so_far))
            if not chunk:
                break
            if b"\x00" in chunk and read_so_far < BINARY_SNIFF_BYTES:
                return (True, "", 0, False)
            chunks.append(chunk)
            read_so_far += len(chunk)
        raw_content = b"".join(chunks)
        file_exceeded = fst.st_size > len(raw_content) or len(raw_content) > max_bytes
    finally:
        os.close(fd)

    if b"\x00" in raw_content[:BINARY_SNIFF_BYTES]:
        return (True, "", 0, False)

    if not raw_content:
        header = f"--- /dev/null\n+++ b/{rel_path}\n"
        bounded, trunc = _truncate_utf8_diff(header, max_bytes)
        return (False, bounded, 0, trunc or file_exceeded)

    decoded = raw_content[:max_bytes].decode("utf-8", errors="replace")
    lines = decoded.splitlines()
    header = f"--- /dev/null\n+++ b/{rel_path}\n@@ -0,0 +1,{len(lines)} @@\n"
    body = "".join(f"+{line}\n" for line in lines)
    diff_text = header + body
    bounded, trunc = _truncate_utf8_diff(diff_text, max_bytes)
    additions, _ = _count_diff_changes(bounded)
    return (False, bounded, additions, trunc or file_exceeded)


def _read_tracked_diff(
    root_path: Path,
    *,
    rel_path: str,
    old_path: str | None,
    status: GitDiffFileStatus,
    has_head: bool,
) -> bytes:
    if has_head:
        if old_path and status in ("renamed", "copied"):
            cmd = [
                "diff",
                "--no-ext-diff",
                "--no-color",
                "-M",
                "HEAD",
                "--",
                old_path,
                rel_path,
            ]
        else:
            cmd = ["diff", "--no-ext-diff", "--no-color", "HEAD", "--", rel_path]
        res = _run_git(root_path, cmd)
        return res.stdout if res is not None and res.returncode in (0, 1) else b""

    # Unborn HEAD: combine staged and unstaged diffs cleanly.
    staged = _run_git(
        root_path,
        ["diff", "--cached", "--no-ext-diff", "--no-color", "--", rel_path],
    )
    unstaged = _run_git(
        root_path,
        ["diff", "--no-ext-diff", "--no-color", "--", rel_path],
    )
    parts: list[bytes] = []
    if staged is not None and staged.returncode in (0, 1) and staged.stdout:
        parts.append(staged.stdout)
    if unstaged is not None and unstaged.returncode in (0, 1) and unstaged.stdout:
        parts.append(unstaged.stdout)
    return b"\n".join(parts)


def collect_project_git_diff(
    *,
    project_slug: str,
    project_name: str,
    project_root_path: str | Path,
) -> ProjectGitDiffResponse:
    """Collect a bounded, read-only Git diff snapshot for a registered project workspace."""
    root_path = Path(project_root_path).expanduser().resolve()
    non_git_response = ProjectGitDiffResponse(
        ok=True,
        project_slug=project_slug,
        project_name=project_name,
        root_path=str(root_path),
        is_git_repo=False,
        branch=None,
        clean=True,
        total_files=0,
        total_additions=0,
        total_deletions=0,
        truncated=False,
        files=[],
    )
    if not root_path.is_dir():
        return non_git_response

    inside = _run_git(root_path, ["rev-parse", "--is-inside-work-tree"])
    if inside is None or inside.returncode != 0 or inside.stdout.strip() != b"true":
        return non_git_response

    top_res = _run_git(root_path, ["rev-parse", "--show-toplevel"])
    if top_res is not None and top_res.returncode == 0 and top_res.stdout.strip():
        toplevel = Path(top_res.stdout.decode("utf-8", errors="replace").strip()).resolve()
    else:
        toplevel = root_path

    head_check = _run_git(root_path, ["rev-parse", "--verify", "HEAD"])
    has_head = head_check is not None and head_check.returncode == 0

    branch: str | None = None
    if has_head:
        branch_res = _run_git(root_path, ["rev-parse", "--abbrev-ref", "HEAD"])
        if branch_res is not None and branch_res.returncode == 0:
            branch = branch_res.stdout.decode("utf-8", errors="replace").strip() or None
    else:
        sym_res = _run_git(root_path, ["symbolic-ref", "--short", "HEAD"])
        if sym_res is not None and sym_res.returncode == 0:
            branch = sym_res.stdout.decode("utf-8", errors="replace").strip() or None

    status_cmd = ["status", "--porcelain=v1", "-uall", "-z"]
    if toplevel != root_path:
        status_cmd.extend(["--", "."])
    status_res = _run_git(root_path, status_cmd)
    if status_res is None or status_res.returncode != 0:
        return ProjectGitDiffResponse(
            ok=True,
            project_slug=project_slug,
            project_name=project_name,
            root_path=str(root_path),
            is_git_repo=True,
            branch=branch,
            clean=True,
            total_files=0,
            total_additions=0,
            total_deletions=0,
            truncated=False,
            files=[],
        )

    entries = _parse_porcelain_z(status_res.stdout)
    files: list[ProjectGitDiffFileView] = []
    remaining_total_bytes = MAX_TOTAL_DIFF_BYTES
    overall_truncated = False

    for entry in entries:
        safe = _normalize_safe_rel_path(
            entry.path,
            root_path=root_path,
            toplevel=toplevel,
        )
        if safe is None:
            continue
        rel_path, candidate = safe

        safe_old_path: str | None = None
        if entry.old_path:
            old_checked = _normalize_safe_rel_path(
                entry.old_path,
                root_path=root_path,
                toplevel=toplevel,
            )
            if old_checked is not None:
                safe_old_path = old_checked[0]

        if len(files) >= MAX_FILES:
            overall_truncated = True
            break

        status, staged, unstaged = _classify_status(entry.index_code, entry.worktree_code)
        per_file_budget = max(0, min(MAX_FILE_DIFF_BYTES, remaining_total_bytes))

        if status == "untracked":
            untracked = _synthesize_untracked_diff(
                rel_path,
                candidate,
                max_bytes=per_file_budget,
            )
            if untracked is None:
                continue
            is_binary, diff_text, additions, file_truncated = untracked
            if file_truncated:
                overall_truncated = True
            remaining_total_bytes = max(
                0,
                remaining_total_bytes - len(diff_text.encode("utf-8")),
            )
            files.append(
                ProjectGitDiffFileView(
                    path=rel_path,
                    old_path=None,
                    status=status,
                    staged=False,
                    unstaged=True,
                    additions=additions,
                    deletions=0,
                    is_binary=is_binary,
                    truncated=file_truncated,
                    diff=diff_text,
                )
            )
            continue

        raw_diff = _read_tracked_diff(
            root_path,
            rel_path=rel_path,
            old_path=safe_old_path,
            status=status,
            has_head=has_head,
        )
        if _is_git_diff_binary(raw_diff):
            files.append(
                ProjectGitDiffFileView(
                    path=rel_path,
                    old_path=safe_old_path,
                    status=status,
                    staged=staged,
                    unstaged=unstaged,
                    additions=0,
                    deletions=0,
                    is_binary=True,
                    truncated=False,
                    diff="",
                )
            )
            continue

        full_diff = raw_diff.decode("utf-8", errors="replace")
        additions, deletions = _count_diff_changes(full_diff)
        bounded_diff, file_truncated = _truncate_utf8_diff(full_diff, per_file_budget)
        if file_truncated:
            overall_truncated = True
        remaining_total_bytes = max(
            0,
            remaining_total_bytes - len(bounded_diff.encode("utf-8")),
        )
        files.append(
            ProjectGitDiffFileView(
                path=rel_path,
                old_path=safe_old_path,
                status=status,
                staged=staged,
                unstaged=unstaged,
                additions=additions,
                deletions=deletions,
                is_binary=False,
                truncated=file_truncated,
                diff=bounded_diff,
            )
        )

    total_additions = sum(item.additions for item in files)
    total_deletions = sum(item.deletions for item in files)
    return ProjectGitDiffResponse(
        ok=True,
        project_slug=project_slug,
        project_name=project_name,
        root_path=str(root_path),
        is_git_repo=True,
        branch=branch,
        clean=len(files) == 0,
        total_files=len(files),
        total_additions=total_additions,
        total_deletions=total_deletions,
        truncated=overall_truncated,
        files=files,
    )


__all__ = [
    "BINARY_SNIFF_BYTES",
    "MAX_FILES",
    "MAX_FILE_DIFF_BYTES",
    "MAX_TOTAL_DIFF_BYTES",
    "collect_project_git_diff",
]

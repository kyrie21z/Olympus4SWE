"""OS-level physical isolation (bwrap --tmpfs) and env hygiene for out-of-repo holdout vaults.

Layer 1 of Phase B's 3-layer defense:
- On Linux hosts with working ``bubblewrap`` (``bwrap``), wrap builder external
  ``AgentDriver`` subprocesses with ``--bind / / --dev /dev --proc /proc
  --unsetenv OLYMPUS_HOME --tmpfs <verification_root>`` so the real out-of-repo
  holdout suite is completely invisible and unwritable to ``read``, ``grep``,
  ``bash``, ``python``, or symlinks while keeping driver auth/toolchains/network
  intact.
- On hosts without working ``bwrap``:
  - ``full`` risk tier fails closed when ``require_os_isolation_for_full=True``
    (Option A).
  - ``light`` / ``standard`` degrade cleanly to ``policy_plus_integrity`` and
    honestly report that isolation level on the verification receipt.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from olympus.core.verification_contracts import IsolationLevel, VerificationRiskTier


class HoldoutIsolationError(RuntimeError):
    """Raised when required OS-level holdout isolation cannot be established."""


@dataclass(frozen=True)
class HoldoutIsolationPlan:
    """Resolved isolation policy applied when launching a non-verifier worker."""

    isolation_level: IsolationLevel
    masked_paths: tuple[str, ...]
    bwrap_bin: str | None
    strip_env_vars: tuple[str, ...] = ("OLYMPUS_HOME",)


@lru_cache(maxsize=1)
def probe_bwrap_tmpfs() -> str | None:
    """Return the ``bwrap`` executable path if Linux user-ns ``--tmpfs`` masking works."""
    bwrap_bin = shutil.which("bwrap", path="/usr/bin:/bin:/usr/local/bin")
    if bwrap_bin is None:
        return None
    try:
        with tempfile.TemporaryDirectory(prefix="olympus-bwrap-probe-") as tmp:
            probe = subprocess.run(
                [
                    bwrap_bin,
                    "--bind",
                    "/",
                    "/",
                    "--dev",
                    "/dev",
                    "--proc",
                    "/proc",
                    "--tmpfs",
                    tmp,
                    "--",
                    "/bin/true",
                ],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        return bwrap_bin if probe.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def collect_mask_targets(verification_root: Path | str) -> tuple[str, ...]:
    """Ensure the verification directory exists and return canonical + lexical mount targets."""
    raw_path = Path(verification_root).expanduser()
    raw_path.mkdir(parents=True, exist_ok=True)
    resolved = raw_path.resolve()
    targets: list[str] = [str(resolved)]
    lexical = str(raw_path)
    if lexical not in targets and Path(lexical).is_dir():
        targets.append(lexical)
    return tuple(targets)


def build_holdout_isolation_plan(
    verification_root: Path | str,
    *,
    risk_tier: VerificationRiskTier = "standard",
    require_os_isolation_for_full: bool = True,
    bwrap_bin_override: str | None = None,
    use_probe: bool = True,
) -> HoldoutIsolationPlan:
    """Resolve the active holdout isolation plan for a builder worker."""
    masked_paths = collect_mask_targets(verification_root)
    bwrap_bin = (
        bwrap_bin_override
        if bwrap_bin_override is not None
        else (probe_bwrap_tmpfs() if use_probe else None)
    )
    if bwrap_bin is not None:
        return HoldoutIsolationPlan(
            isolation_level="os_bwrap",
            masked_paths=masked_paths,
            bwrap_bin=bwrap_bin,
        )
    if risk_tier == "full" and require_os_isolation_for_full:
        raise HoldoutIsolationError(
            "OS-level holdout isolation (bwrap) is unavailable on this host, and "
            "risk_tier='full' requires fail-closed holdout isolation. Install bubblewrap "
            "or explicitly set require_os_holdout_isolation_for_full=false in launch_card.yaml."
        )
    return HoldoutIsolationPlan(
        isolation_level="policy_plus_integrity",
        masked_paths=masked_paths,
        bwrap_bin=None,
    )


def wrap_command_with_holdout_isolation(
    cmd: Sequence[str],
    masked_paths: Sequence[str],
    *,
    bwrap_bin: str | None = None,
) -> list[str]:
    """Wrap an external AgentDriver command with ``bwrap --tmpfs`` holdout masking."""
    command_list = list(cmd)
    if not masked_paths:
        return command_list
    resolved_bwrap = bwrap_bin if bwrap_bin is not None else probe_bwrap_tmpfs()
    if resolved_bwrap is None:
        return command_list

    wrapper: list[str] = [
        resolved_bwrap,
        "--bind",
        "/",
        "/",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--unsetenv",
        "OLYMPUS_HOME",
    ]
    seen: set[str] = set()
    for raw_target in masked_paths:
        target_path = Path(raw_target).expanduser()
        target_path.mkdir(parents=True, exist_ok=True)
        for candidate in (str(target_path.resolve()), str(target_path)):
            if candidate not in seen and Path(candidate).is_dir():
                seen.add(candidate)
                wrapper.extend(["--tmpfs", candidate])
    wrapper.append("--")
    wrapper.extend(command_list)
    return wrapper

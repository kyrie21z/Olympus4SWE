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
    explicitly declare ``isolation_guarantee`` and ``residual_risk``: post-hoc
    SHA-256 tamper detection, DiffGate escaping-symlink rejection, policy path
    blocking, and env sanitization remain active, but external CLI subprocesses
    are not kernel-isolated from actively reading absolute host paths.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from olympus.core.verification_contracts import IsolationLevel, VerificationRiskTier

logger = logging.getLogger(__name__)

DEFAULT_STRIP_ENV_VARS: tuple[str, ...] = (
    "OLYMPUS_HOME",
    "OLYMPUS_VERIFICATION_ROOT",
    "OLYMPUS_HOLDOUT_DIR",
    "OLYMPUS_VAULT_ROOT",
)

OS_BWRAP_ISOLATION_GUARANTEE = (
    "kernel_mount_mask_plus_integrity: Linux bubblewrap (bwrap --tmpfs) hides the "
    "out-of-repo verification vault at the OS mount-namespace layer against read, "
    "write, and symlink access, backed by env sanitization and SHA-256 vault "
    "integrity verification."
)
POLICY_PLUS_INTEGRITY_GUARANTEE = (
    "policy_mask_plus_post_hoc_integrity: Provides post-hoc SHA-256 tamper "
    "detection, DiffGate escaping-symlink rejection, driver policy path blocking, "
    "and environment-variable sanitization; does NOT provide kernel-level "
    "prevention of active absolute-path reads by external CLI subprocesses."
)
POLICY_PLUS_INTEGRITY_RESIDUAL_RISK = (
    "Degraded non-bwrap host: external CLI tools with shell or subprocess "
    "permissions can actively read absolute host paths outside the workspace. "
    "Strong adversarial holdout confidentiality requires Linux bubblewrap "
    "(bwrap) or risk_tier='full' (fail-closed)."
)


class HoldoutIsolationError(RuntimeError):
    """Raised when required OS-level holdout isolation cannot be established."""


def describe_holdout_isolation(isolation_level: IsolationLevel) -> tuple[str, str | None]:
    """Return ``(isolation_guarantee, residual_risk)`` for the given isolation level."""
    if isolation_level == "os_bwrap":
        return OS_BWRAP_ISOLATION_GUARANTEE, None
    return POLICY_PLUS_INTEGRITY_GUARANTEE, POLICY_PLUS_INTEGRITY_RESIDUAL_RISK


def _build_masked_path_patterns(masked_paths: Sequence[str]) -> tuple[re.Pattern[str], ...]:
    """Compile path-boundary regexes matching canonical and lexical masked paths."""
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in masked_paths:
        raw_str = str(raw).strip()
        if not raw_str:
            continue
        expanded = Path(raw_str).expanduser()
        candidates = (str(expanded), str(expanded.resolve(strict=False)))
        for cand in candidates:
            norm = cand.rstrip("/\\")
            if not norm or norm in seen:
                continue
            seen.add(norm)
            normalized.append(norm)
    return tuple(
        re.compile(
            rf"(?:^|[=:,;\s'\"(\[{{@]|file://){re.escape(norm)}(?:[/\\:,;\s'\")\]\}}]|\Z)"
        )
        for norm in normalized
    )


def sanitize_holdout_env(
    env: Mapping[str, str],
    *,
    masked_paths: Sequence[str] = (),
    strip_env_vars: Sequence[str] = DEFAULT_STRIP_ENV_VARS,
    allow_env_vars: Sequence[str] = (),
) -> dict[str, str]:
    """Return a copy of ``env`` stripped of vault env keys and masked-path leaks.

    Always removes ``strip_env_vars`` (case-insensitively) and drops any other
    variable (not explicitly listed in ``allow_env_vars``) whose value references
    any masked holdout path.
    """
    strip_upper = {key.strip().upper() for key in strip_env_vars if key and key.strip()}
    allow_set = {key.strip() for key in allow_env_vars if key and key.strip()}
    patterns = _build_masked_path_patterns(masked_paths)

    sanitized: dict[str, str] = {}
    for key, value in env.items():
        if key.upper() in strip_upper:
            continue
        if key not in allow_set and patterns and any(pat.search(value) for pat in patterns):
            continue
        sanitized[key] = value
    return sanitized


@dataclass(frozen=True)
class HoldoutIsolationPlan:
    """Resolved isolation policy applied when launching a non-verifier worker."""

    isolation_level: IsolationLevel
    masked_paths: tuple[str, ...]
    bwrap_bin: str | None
    strip_env_vars: tuple[str, ...] = DEFAULT_STRIP_ENV_VARS
    isolation_guarantee: str = ""
    residual_risk: str | None = None

    def __post_init__(self) -> None:
        default_guarantee, default_risk = describe_holdout_isolation(self.isolation_level)
        if not self.isolation_guarantee:
            object.__setattr__(self, "isolation_guarantee", default_guarantee)
        if self.residual_risk is None and default_risk is not None:
            object.__setattr__(self, "residual_risk", default_risk)

    @property
    def is_degraded(self) -> bool:
        """Return True when OS-level mount isolation is not active."""
        return self.isolation_level != "os_bwrap"

    def to_receipt_metadata(self) -> dict[str, str | bool | None]:
        """Return structured trust-boundary metadata for receipts, logs, and audit events."""
        return {
            "isolation_level": self.isolation_level,
            "degraded": self.is_degraded,
            "isolation_guarantee": self.isolation_guarantee,
            "residual_risk": self.residual_risk,
        }

    def sanitize_env(
        self,
        env: Mapping[str, str],
        *,
        allow_env_vars: Sequence[str] = (),
    ) -> dict[str, str]:
        """Strip holdout env vars and any values exposing masked holdout paths."""
        return sanitize_holdout_env(
            env,
            masked_paths=self.masked_paths,
            strip_env_vars=self.strip_env_vars,
            allow_env_vars=allow_env_vars,
        )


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
        guarantee, risk = describe_holdout_isolation("os_bwrap")
        return HoldoutIsolationPlan(
            isolation_level="os_bwrap",
            masked_paths=masked_paths,
            bwrap_bin=bwrap_bin,
            isolation_guarantee=guarantee,
            residual_risk=risk,
        )
    if risk_tier == "full" and require_os_isolation_for_full:
        raise HoldoutIsolationError(
            "OS-level holdout isolation (bwrap) is unavailable on this host, and "
            "risk_tier='full' requires fail-closed holdout isolation. Install bubblewrap "
            "or explicitly set require_os_holdout_isolation_for_full=false in launch_card.yaml."
        )
    guarantee, risk = describe_holdout_isolation("policy_plus_integrity")
    logger.warning(
        "Holdout isolation degraded to policy_plus_integrity (risk_tier=%s): %s",
        risk_tier,
        risk,
    )
    return HoldoutIsolationPlan(
        isolation_level="policy_plus_integrity",
        masked_paths=masked_paths,
        bwrap_bin=None,
        isolation_guarantee=guarantee,
        residual_risk=risk,
    )


def wrap_command_with_holdout_isolation(
    cmd: Sequence[str],
    masked_paths: Sequence[str],
    *,
    bwrap_bin: str | None = None,
    strip_env_vars: Sequence[str] = DEFAULT_STRIP_ENV_VARS,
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
    ]
    seen_env: set[str] = set()
    for env_key in strip_env_vars:
        cleaned_key = env_key.strip()
        if cleaned_key and cleaned_key not in seen_env:
            seen_env.add(cleaned_key)
            wrapper.extend(["--unsetenv", cleaned_key])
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

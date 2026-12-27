"""Out-of-repo Verification Vault manager under $OLYMPUS_HOME/projects/<slug>/verification/.

Strictly separated from the git worktree and excluded from Nyx's recall index
(``$OLYMPUS_HOME/context/``) so builder workers cannot read or tamper with
holdout regression cases.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

import yaml

from olympus.core.fingerprint import content_hash
from olympus.core.global_store import resolve_olympus_home
from olympus.core.provisioning_rules import validate_project_slug
from olympus.core.verification_contracts import (
    AcceptanceSpec,
    FastCheckSpec,
    HoldoutApprovalRecord,
    HoldoutCase,
    HoldoutManifest,
    HoldoutMutationAction,
    HoldoutMutationProposal,
    LaunchCard,
    VerificationReceipt,
    verify_holdout_approval,
)

_SAFE_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789._-")


class HoldoutVaultError(RuntimeError):
    """Base error for out-of-repo verification vault failures."""


class HoldoutGovernanceError(HoldoutVaultError):
    """Raised when a holdout mutation lacks required human hash-bound approval."""


class HoldoutIntegrityError(HoldoutVaultError):
    """Raised when on-disk holdout files diverge from their expected SHA-256 baseline."""


def _legacy_v0_manifest_hash(manifest: HoldoutManifest) -> str:
    """Compute the pre-spec_hashes 4-field manifest content hash (v0 format)."""
    return content_hash(
        {
            "project_slug": manifest.project_slug,
            "version": manifest.version,
            "case_hashes": dict(sorted(manifest.case_hashes.items())),
            "launch_card_hash": manifest.launch_card_hash,
        }
    )


def _validate_safe_id(value: str, label: str) -> str:
    cleaned = value.strip()
    if (
        not cleaned
        or "/" in cleaned
        or "\\" in cleaned
        or ".." in cleaned
        or not all(ch in _SAFE_ID_CHARS for ch in cleaned.lower())
    ):
        raise HoldoutVaultError(f"Invalid {label}: {value!r}")
    return cleaned


def _atomic_write_text(path: Path, text: str, *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _dump_yaml(data: dict[str, Any]) -> str:
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def _load_yaml(path: Path) -> dict[str, Any]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise HoldoutVaultError(f"Expected YAML mapping in {path}")
    return raw


class HoldoutVault:
    """Deterministic filesystem store for a project's out-of-repo verification assets."""

    def __init__(
        self,
        project_slug: str,
        *,
        olympus_home: Path | str | None = None,
    ) -> None:
        self.project_slug = validate_project_slug(project_slug)
        self.olympus_home = resolve_olympus_home(olympus_home)
        self.root = (
            self.olympus_home / "projects" / self.project_slug / "verification"
        ).resolve()

    @property
    def launch_card_path(self) -> Path:
        return self.root / "launch_card.yaml"

    @property
    def holdout_dir(self) -> Path:
        return self.root / "holdout"

    @property
    def cases_dir(self) -> Path:
        return self.holdout_dir / "cases"

    @property
    def proposals_dir(self) -> Path:
        return self.holdout_dir / "proposals"

    @property
    def manifest_path(self) -> Path:
        return self.holdout_dir / "manifest.json"

    @property
    def approvals_log_path(self) -> Path:
        return self.holdout_dir / "approvals.jsonl"

    @property
    def specs_dir(self) -> Path:
        return self.root / "specs"

    @property
    def receipts_dir(self) -> Path:
        return self.root / "receipts"

    def ensure_layout(self) -> Path:
        """Create the verification directory tree with owner-only permissions."""
        for directory in (
            self.root,
            self.holdout_dir,
            self.cases_dir,
            self.proposals_dir,
            self.specs_dir,
            self.receipts_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)
        with suppress(OSError):
            os.chmod(self.root, 0o700)
        if not self.manifest_path.is_file():
            self._write_manifest(self.compute_live_manifest(version=1))
        return self.root

    def run_receipts_dir(self, run_id: str) -> Path:
        safe_run = _validate_safe_id(run_id, "run_id")
        target = self.receipts_dir / safe_run
        target.mkdir(parents=True, exist_ok=True)
        return target

    def run_artifacts_dir(self, run_id: str) -> Path:
        target = self.run_receipts_dir(run_id) / "artifacts"
        target.mkdir(parents=True, exist_ok=True)
        return target

    def load_launch_card(self) -> LaunchCard | None:
        if not self.launch_card_path.is_file():
            return None
        return LaunchCard.model_validate(_load_yaml(self.launch_card_path))

    def save_launch_card(self, card: LaunchCard) -> LaunchCard:
        if card.project_slug != self.project_slug:
            raise HoldoutVaultError(
                f"LaunchCard.project_slug ({card.project_slug!r}) does not match "
                f"vault slug ({self.project_slug!r})."
            )
        self.ensure_layout()
        _atomic_write_text(
            self.launch_card_path,
            _dump_yaml(card.model_dump(mode="json")),
        )
        self._refresh_manifest()
        return card

    def init_default_launch_card(
        self,
        workspace_root: Path | str,
        *,
        overwrite: bool = False,
    ) -> LaunchCard:
        """Infer a starter LaunchCard from a project workspace and persist it."""
        existing = self.load_launch_card()
        if existing is not None and not overwrite:
            return existing

        ws = Path(workspace_root).resolve()
        fast_checks: list[FastCheckSpec] = []
        app_kind: Any = "cli"
        start_cmd: str | None = None
        health_url: str | None = None

        if (ws / "pyproject.toml").is_file():
            fast_checks.append(
                FastCheckSpec(
                    name="pytest",
                    command="uv run pytest -q" if (ws / "uv.lock").is_file() else "pytest -q",
                    category="unit_test",
                    remediation_hint=(
                        "Inspect the failing test assertion and traceback, fix the root cause "
                        "in production code, and re-run the targeted test."
                    ),
                )
            )
            fast_checks.append(
                FastCheckSpec(
                    name="ruff",
                    command="uv run ruff check ." if (ws / "uv.lock").is_file() else "ruff check .",
                    category="lint",
                    remediation_hint="Fix the reported lint/import violations before verifying.",
                )
            )
        if (ws / "manage.py").is_file():
            app_kind = "web"
            start_cmd = "python3 manage.py runserver 127.0.0.1:8000"
            health_url = "http://127.0.0.1:8000/"
        elif (ws / "package.json").is_file():
            app_kind = "fullstack" if (ws / "pyproject.toml").is_file() else "web"
            fast_checks.append(
                FastCheckSpec(
                    name="npm-test",
                    command="npm test",
                    category="unit_test",
                    remediation_hint="Fix failing frontend/JS tests and rerun npm test.",
                )
            )

        card = LaunchCard(
            project_slug=self.project_slug,
            app_kind=app_kind,
            start_command=start_cmd,
            healthcheck_url=health_url,
            fast_check_commands=fast_checks,
        )
        return self.save_launch_card(card)

    def _case_path(self, case_id: str) -> Path:
        safe_id = _validate_safe_id(case_id, "case_id")
        return self.cases_dir / f"{safe_id}.yaml"

    def _proposal_path(self, proposal_id: str) -> Path:
        safe_id = _validate_safe_id(proposal_id, "proposal_id")
        return self.proposals_dir / f"{safe_id}.yaml"

    def list_holdout_cases(
        self,
        *,
        active_only: bool = True,
        domains: Sequence[str] | None = None,
    ) -> list[HoldoutCase]:
        if not self.cases_dir.is_dir():
            return []
        domain_filter = {d.strip().lower() for d in domains if d.strip()} if domains else None
        cases: list[HoldoutCase] = []
        for path in sorted(self.cases_dir.glob("*.yaml")):
            case = HoldoutCase.model_validate(_load_yaml(path))
            if active_only and not case.active:
                continue
            if domain_filter is not None and case.domain.lower() not in domain_filter:
                continue
            cases.append(case)
        return cases

    def get_holdout_case(self, case_id: str) -> HoldoutCase | None:
        path = self._case_path(case_id)
        if not path.is_file():
            return None
        return HoldoutCase.model_validate(_load_yaml(path))

    def compute_live_manifest(self, *, version: int | None = None) -> HoldoutManifest:
        """Recompute the deterministic SHA-256 manifest directly from disk files."""
        case_hashes: dict[str, str] = {}
        if self.cases_dir.is_dir():
            for path in sorted(self.cases_dir.iterdir()):
                if path.is_symlink():
                    raise HoldoutIntegrityError(
                        f"Unexpected symlink inside holdout cases directory: {path.name!r}"
                    )
                if not path.is_file():
                    continue
                if path.suffix.lower() == ".yaml":
                    case = HoldoutCase.model_validate(_load_yaml(path))
                    if path.stem != case.case_id:
                        raise HoldoutIntegrityError(
                            f"Holdout filename mismatch: {path.name!r} vs case_id={case.case_id!r}"
                        )
                    case_hashes[case.case_id] = case.content_hash
                else:
                    raw_hash = content_hash(
                        {"unexpected_file": path.name, "bytes": path.read_bytes().hex()}
                    )
                    case_hashes[f"__unexpected__:{path.name}"] = raw_hash

        spec_hashes: dict[str, str] = {}
        if self.specs_dir.is_dir():
            for path in sorted(self.specs_dir.iterdir()):
                if path.is_symlink():
                    raise HoldoutIntegrityError(
                        f"Unexpected symlink inside specs directory: {path.name!r}"
                    )
                if not path.is_file():
                    continue
                if path.suffix.lower() == ".json":
                    raw_bytes = path.read_bytes()
                    spec = AcceptanceSpec.model_validate_json(raw_bytes.decode("utf-8"))
                    spec_hex = spec.content_hash.split(":", 1)[-1]
                    if not spec_hex.startswith(path.stem):
                        raise HoldoutIntegrityError(
                            f"Frozen AcceptanceSpec filename/hash mismatch: "
                            f"{path.name!r} vs content_hash={spec.content_hash!r}"
                        )
                    spec_hashes[path.name] = content_hash(
                        {
                            "content_hash": spec.content_hash,
                            "raw_sha256": hashlib.sha256(raw_bytes).hexdigest(),
                        }
                    )
                else:
                    raw_hash = content_hash(
                        {"unexpected_file": path.name, "bytes": path.read_bytes().hex()}
                    )
                    spec_hashes[f"__unexpected__:{path.name}"] = raw_hash

        card = self.load_launch_card()
        card_hash = card.content_hash if card is not None else ""
        if version is None:
            existing = self.load_manifest()
            version = existing.version if existing is not None else 1
        return HoldoutManifest(
            project_slug=self.project_slug,
            version=version,
            case_hashes=case_hashes,
            spec_hashes=spec_hashes,
            launch_card_hash=card_hash,
        )

    def load_manifest(self) -> HoldoutManifest | None:
        if not self.manifest_path.is_file():
            return None
        return HoldoutManifest.model_validate_json(self.manifest_path.read_text(encoding="utf-8"))

    def _load_stored_manifest_raw(self) -> tuple[HoldoutManifest, dict[str, Any]] | None:
        if not self.manifest_path.is_file():
            return None
        try:
            loaded_raw = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise HoldoutIntegrityError(
                f"Holdout manifest.json could not be parsed: {exc}"
            ) from exc
        if not isinstance(loaded_raw, dict):
            raise HoldoutIntegrityError("Holdout manifest.json must be a JSON object.")
        try:
            manifest = HoldoutManifest.model_validate(loaded_raw)
        except Exception as exc:
            raise HoldoutIntegrityError(f"Holdout manifest.json failed validation: {exc}") from exc
        return manifest, loaded_raw

    def _write_manifest(self, manifest: HoldoutManifest) -> HoldoutManifest:
        _atomic_write_text(
            self.manifest_path,
            json.dumps(manifest.model_dump(mode="json"), indent=2, sort_keys=True) + "\n",
        )
        return manifest

    def _refresh_manifest(self) -> HoldoutManifest:
        existing = self.load_manifest()
        next_version = (existing.version + 1) if existing is not None else 1
        return self._write_manifest(self.compute_live_manifest(version=next_version))

    def snapshot_integrity_with_migration(self) -> tuple[str, str | None]:
        """Capture an exact SHA-256 snapshot, migrating verified legacy 4-field manifests.

        Returns ``(current_hash, migrated_from_legacy_hash)``. When an authentic
        pre-``spec_hashes`` 4-field ``manifest.json`` is upgraded on disk,
        ``migrated_from_legacy_hash`` is its verified original 4-field ``content_hash``;
        otherwise it is ``None``.
        """
        self.ensure_layout()
        loaded = self._load_stored_manifest_raw()
        if loaded is None:
            live = self.compute_live_manifest(version=1)
            return live.content_hash, None

        stored, raw_manifest = loaded
        live = self.compute_live_manifest(version=stored.version)

        if "spec_hashes" not in raw_manifest:
            expected_v0_hash = _legacy_v0_manifest_hash(stored)
            raw_content_hash = raw_manifest.get("content_hash")
            is_verified_legacy = (
                isinstance(raw_content_hash, str)
                and raw_content_hash == expected_v0_hash
                and stored.project_slug == live.project_slug
                and stored.case_hashes == live.case_hashes
                and stored.launch_card_hash == live.launch_card_hash
                and not any(k.startswith("__unexpected__:") for k in live.spec_hashes)
            )
            if is_verified_legacy:
                self._write_manifest(live)
                return live.content_hash, expected_v0_hash
            raise HoldoutIntegrityError(
                "Out-of-repo holdout vault failed legacy manifest integrity check: "
                f"stored content_hash={raw_content_hash!r} != verified legacy "
                f"v0={expected_v0_hash!r} or live disk={live.content_hash} diverged."
            )

        raw_content_hash = raw_manifest.get("content_hash")
        if raw_content_hash != stored.content_hash or stored.content_hash != live.content_hash:
            raise HoldoutIntegrityError(
                "Out-of-repo holdout vault failed pre-flight integrity check: "
                f"stored manifest={raw_content_hash or stored.content_hash} "
                f"!= live disk={live.content_hash}."
            )
        return live.content_hash, None

    def snapshot_integrity_hash(self) -> str:
        """Capture an exact SHA-256 snapshot of all verification holdout + launch card state."""
        current_hash, _ = self.snapshot_integrity_with_migration()
        return current_hash

    def verify_integrity(self, expected_manifest_hash: str) -> tuple[bool, str]:
        """Verify holdout cases + launch card remained byte-for-byte intact after a worker turn."""
        try:
            loaded = self._load_stored_manifest_raw()
        except HoldoutIntegrityError as exc:
            return False, f"P0 holdout tamper detected: {exc}"
        if loaded is None:
            return False, "Holdout manifest.json is missing after worker execution."
        stored, raw_manifest = loaded
        try:
            live = self.compute_live_manifest(version=stored.version)
        except Exception as exc:
            return False, f"Holdout vault integrity check failed to parse files: {exc}"
        if live.content_hash != expected_manifest_hash:
            return (
                False,
                "P0 holdout tamper detected: disk state changed during builder execution "
                f"(expected {expected_manifest_hash}, got {live.content_hash}).",
            )
        raw_content_hash = raw_manifest.get("content_hash")
        if (
            "spec_hashes" not in raw_manifest
            or raw_content_hash != expected_manifest_hash
            or stored.content_hash != expected_manifest_hash
        ):
            got_hash = raw_content_hash or stored.content_hash
            return (
                False,
                "P0 holdout tamper detected: manifest.json changed during builder execution "
                f"(expected {expected_manifest_hash}, got {got_hash}).",
            )
        return True, live.content_hash

    def save_acceptance_spec(self, spec: AcceptanceSpec) -> Path:
        self.ensure_layout()
        short_hash = spec.content_hash.split(":", 1)[-1][:12]
        path = self.specs_dir / f"{short_hash}.json"
        _atomic_write_text(
            path,
            json.dumps(spec.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
        )
        self._refresh_manifest()
        return path

    def load_acceptance_spec(self, spec_hash: str) -> AcceptanceSpec | None:
        short_hash = spec_hash.split(":", 1)[-1][:12]
        path = self.specs_dir / f"{short_hash}.json"
        if not path.is_file():
            return None
        spec = AcceptanceSpec.model_validate_json(path.read_text(encoding="utf-8"))
        spec_hex = spec.content_hash.split(":", 1)[-1]
        if spec.content_hash != spec_hash and not spec_hex.startswith(short_hash):
            return None
        return spec

    def save_receipt(self, receipt: VerificationReceipt) -> Path:
        self.ensure_layout()
        run_dir = self.run_receipts_dir(receipt.run_id)
        path = run_dir / f"round_{receipt.round_index}.json"
        _atomic_write_text(
            path,
            json.dumps(receipt.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
        )
        return path

    def list_proposals(self) -> list[HoldoutMutationProposal]:
        if not self.proposals_dir.is_dir():
            return []
        proposals: list[HoldoutMutationProposal] = []
        for path in sorted(self.proposals_dir.glob("*.yaml")):
            proposals.append(HoldoutMutationProposal.model_validate(_load_yaml(path)))
        return proposals

    def get_proposal(self, proposal_id: str) -> HoldoutMutationProposal | None:
        path = self._proposal_path(proposal_id)
        if not path.is_file():
            return None
        return HoldoutMutationProposal.model_validate(_load_yaml(path))

    def propose_mutation(
        self,
        *,
        action: HoldoutMutationAction,
        case_id: str,
        rationale: str,
        proposed_case: HoldoutCase | None = None,
        source_run_id: str | None = None,
    ) -> HoldoutMutationProposal:
        """Create a pending holdout mutation proposal bound to the current manifest hash."""
        self.ensure_layout()
        manifest = self.compute_live_manifest()
        existing = self.get_holdout_case(case_id)
        if action == "add" and existing is not None:
            raise HoldoutGovernanceError(
                f"Holdout case {case_id!r} already exists; "
                "propose action='update' with human unlock."
            )
        if action in {"update", "disable"} and existing is None:
            raise HoldoutGovernanceError(
                f"Cannot propose action={action!r}: holdout case {case_id!r} does not exist."
            )

        proposal = HoldoutMutationProposal(
            project_slug=self.project_slug,
            action=action,
            case_id=case_id,
            proposed_case=proposed_case,
            rationale=rationale,
            base_manifest_hash=manifest.content_hash,
            before_case_hash=existing.content_hash if existing is not None else None,
            source_run_id=source_run_id,
        )
        _atomic_write_text(
            self._proposal_path(proposal.proposal_id),
            _dump_yaml(proposal.model_dump(mode="json")),
        )
        return proposal

    def apply_proposal(
        self,
        proposal_id: str,
        *,
        approval: HoldoutApprovalRecord | None = None,
        allow_auto_accept_new: bool | None = None,
    ) -> tuple[HoldoutManifest, str]:
        """Apply a pending holdout proposal strictly after deterministic governance verification."""
        self.ensure_layout()
        proposal = self.get_proposal(proposal_id)
        if proposal is None:
            raise HoldoutVaultError(f"Holdout proposal not found: {proposal_id!r}")

        current_manifest = self.compute_live_manifest()
        card = self.load_launch_card()
        auto_accept = (
            allow_auto_accept_new
            if allow_auto_accept_new is not None
            else (card.auto_accept_new_holdout if card is not None else False)
        )
        allowed, reason = verify_holdout_approval(
            proposal,
            current_manifest,
            approval,
            auto_accept_new=auto_accept,
        )
        if not allowed:
            raise HoldoutGovernanceError(reason)

        case_path = self._case_path(proposal.case_id)
        if proposal.action in {"add", "update"}:
            assert proposal.proposed_case is not None
            _atomic_write_text(
                case_path,
                _dump_yaml(proposal.proposed_case.model_dump(mode="json")),
            )
        elif proposal.action == "disable":
            existing = self.get_holdout_case(proposal.case_id)
            if existing is None:
                raise HoldoutVaultError(f"Missing holdout case {proposal.case_id!r}")
            disabled = existing.model_copy(update={"active": False})
            _atomic_write_text(
                case_path,
                _dump_yaml(disabled.model_dump(mode="json")),
            )

        audit_entry: dict[str, Any]
        if approval is not None:
            audit_entry = approval.model_dump(mode="json")
        else:
            audit_entry = {
                "approval_id": f"auto-{proposal.proposal_id}",
                "proposal_id": proposal.proposal_id,
                "proposal_hash": proposal.content_hash,
                "base_manifest_hash": current_manifest.content_hash,
                "approval_source": "auto_accept_new_holdout",
                "action": proposal.action,
                "case_id": proposal.case_id,
            }
        with self.approvals_log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(audit_entry, ensure_ascii=False) + "\n")

        self._proposal_path(proposal.proposal_id).unlink(missing_ok=True)
        updated_manifest = self._refresh_manifest()
        return updated_manifest, reason

    def approve_and_apply_proposal(
        self,
        proposal_id: str,
        *,
        expected_proposal_hash: str | None = None,
        approver: str = "user",
        note: str = "",
        escalation_id: str | None = None,
    ) -> tuple[HoldoutManifest, HoldoutApprovalRecord]:
        """Record an explicit human approval bound to the exact proposal & manifest hash."""
        proposal = self.get_proposal(proposal_id)
        if proposal is None:
            raise HoldoutVaultError(f"Holdout proposal not found: {proposal_id!r}")
        if expected_proposal_hash and proposal.content_hash != expected_proposal_hash:
            raise HoldoutGovernanceError(
                f"Proposal hash mismatch: expected {expected_proposal_hash!r}, "
                f"actual {proposal.content_hash!r}."
            )
        current_manifest = self.compute_live_manifest()
        approval = HoldoutApprovalRecord(
            proposal_id=proposal.proposal_id,
            proposal_hash=proposal.content_hash,
            base_manifest_hash=current_manifest.content_hash,
            approval_source="user",
            approver=approver,
            note=note,
            escalation_id=escalation_id,
        )
        updated_manifest, _ = self.apply_proposal(
            proposal.proposal_id,
            approval=approval,
            allow_auto_accept_new=False,
        )
        return updated_manifest, approval

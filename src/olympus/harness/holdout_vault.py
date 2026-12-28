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
    HoldoutCase,
    HoldoutManifest,
    LaunchCard,
    VerificationReceipt,
)

_SAFE_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789._-")


class HoldoutVaultError(RuntimeError):
    """Base error for out-of-repo verification vault failures."""


class HoldoutIntegrityError(HoldoutVaultError):
    """Raised when on-disk holdout files diverge from their expected SHA-256 baseline."""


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
    def manifest_path(self) -> Path:
        return self.holdout_dir / "manifest.json"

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
        raw = _load_yaml(self.launch_card_path)
        raw.pop("auto_accept_new_holdout", None)
        return LaunchCard.model_validate(raw)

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

    def _case_path(self, case_id: str) -> Path:
        safe_id = _validate_safe_id(case_id, "case_id")
        return self.cases_dir / f"{safe_id}.yaml"

    def save_holdout_case(self, case: HoldoutCase) -> HoldoutManifest:
        """Persist a read-only holdout regression case and refresh the manifest."""
        self.ensure_layout()
        _atomic_write_text(
            self._case_path(case.case_id),
            _dump_yaml(case.model_dump(mode="json")),
        )
        return self._refresh_manifest()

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

    def snapshot_integrity_hash(self) -> str:
        """Capture an exact SHA-256 snapshot of holdout, spec, and launch card state."""
        self.ensure_layout()
        loaded = self._load_stored_manifest_raw()
        if loaded is None:
            return self.compute_live_manifest(version=1).content_hash

        stored, raw_manifest = loaded
        live = self.compute_live_manifest(version=stored.version)
        raw_content_hash = raw_manifest.get("content_hash")
        if (
            "spec_hashes" not in raw_manifest
            or raw_content_hash != stored.content_hash
            or stored.content_hash != live.content_hash
        ):
            raise HoldoutIntegrityError(
                "Out-of-repo holdout vault failed pre-flight integrity check: "
                f"stored manifest={raw_content_hash or stored.content_hash} "
                f"!= live disk={live.content_hash}."
            )
        return live.content_hash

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

    def list_receipts(self, run_id: str) -> list[VerificationReceipt]:
        """Return persisted verification receipts for ``run_id`` sorted by round_index."""
        safe_run = _validate_safe_id(run_id, "run_id")
        run_dir = self.receipts_dir / safe_run
        if not run_dir.is_dir():
            return []
        receipts: list[VerificationReceipt] = []
        for entry in sorted(run_dir.glob("round_*.json")):
            if not entry.is_file():
                continue
            try:
                receipts.append(
                    VerificationReceipt.model_validate_json(entry.read_text(encoding="utf-8"))
                )
            except Exception:  # noqa: BLE001 - tolerate partially written/corrupt receipt files
                continue
        receipts.sort(key=lambda item: (item.round_index, item.created_at))
        return receipts

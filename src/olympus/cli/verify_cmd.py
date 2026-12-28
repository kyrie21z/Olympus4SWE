"""CLI command for inspecting out-of-repo verification vault status."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Annotated

import typer

from olympus.harness.holdout_isolation import probe_bwrap_tmpfs
from olympus.harness.holdout_vault import HoldoutVault

verify_app = typer.Typer(
    name="verify",
    help="Inspect out-of-repo verification specs, receipts, holdout cases, and isolation status.",
    no_args_is_help=True,
)


def _resolve_slug(slug: str | None, workspace: Path) -> str:
    if slug and slug.strip():
        return slug.strip()
    raw = re.sub(r"[^a-z0-9-]+", "-", workspace.resolve().name.lower()).strip("-")
    return raw[:48].strip("-") or "project"


@verify_app.command("status")
def verification_status(
    workspace: Annotated[
        Path,
        typer.Option("--workspace", "-w", help="Project workspace root."),
    ] = Path("."),
    slug: Annotated[
        str | None,
        typer.Option("--slug", help="Project slug under $OLYMPUS_HOME/projects/<slug>/."),
    ] = None,
    olympus_home: Annotated[
        Path | None,
        typer.Option("--olympus-home", help="Override $OLYMPUS_HOME directory."),
    ] = None,
) -> None:
    """Inspect out-of-repo verification specs, receipts, holdout cases, and bwrap status."""
    ws = workspace.resolve()
    resolved_slug = _resolve_slug(slug, ws)
    vault = HoldoutVault(resolved_slug, olympus_home=olympus_home)
    if not vault.root.is_dir():
        typer.echo(
            json.dumps(
                {
                    "project_slug": resolved_slug,
                    "initialized": False,
                    "verification_root": str(vault.root),
                    "bwrap_available": probe_bwrap_tmpfs() is not None,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return

    card = vault.load_launch_card()
    manifest = vault.compute_live_manifest()
    cases = vault.list_holdout_cases(active_only=False)
    typer.echo(
        json.dumps(
            {
                "project_slug": resolved_slug,
                "initialized": True,
                "verification_root": str(vault.root),
                "specs_dir": str(vault.specs_dir),
                "receipts_dir": str(vault.receipts_dir),
                "bwrap_available": probe_bwrap_tmpfs() is not None,
                "manifest_version": manifest.version,
                "manifest_hash": manifest.content_hash,
                "launch_card_present": card is not None,
                "active_holdout_count": sum(1 for c in cases if c.active),
                "holdout_cases": [
                    {
                        "case_id": c.case_id,
                        "title": c.title,
                        "domain": c.domain,
                        "kind": c.kind,
                        "active": c.active,
                        "content_hash": c.content_hash,
                    }
                    for c in cases
                ],
            },
            indent=2,
            ensure_ascii=False,
        )
    )

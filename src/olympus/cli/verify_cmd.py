"""CLI commands for managing out-of-repo verification launch cards and holdout suites."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Annotated

import typer

from olympus.harness.holdout_isolation import probe_bwrap_tmpfs
from olympus.harness.holdout_vault import (
    HoldoutGovernanceError,
    HoldoutVault,
    HoldoutVaultError,
)

verify_app = typer.Typer(
    name="verify",
    help="Manage out-of-repo launch cards, holdout regression suites, and human unlock approvals.",
    no_args_is_help=True,
)


def _resolve_slug(slug: str | None, workspace: Path) -> str:
    if slug and slug.strip():
        return slug.strip()
    raw = re.sub(r"[^a-z0-9-]+", "-", workspace.resolve().name.lower()).strip("-")
    return raw[:48].strip("-") or "project"


@verify_app.command("init")
def init_verification(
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
    overwrite: Annotated[
        bool,
        typer.Option("--overwrite", help="Overwrite an existing launch_card.yaml."),
    ] = False,
) -> None:
    """Initialize $OLYMPUS_HOME/projects/<slug>/verification/ and starter launch_card.yaml."""
    ws = workspace.resolve()
    resolved_slug = _resolve_slug(slug, ws)
    vault = HoldoutVault(resolved_slug, olympus_home=olympus_home)
    card = vault.init_default_launch_card(ws, overwrite=overwrite)
    manifest = vault.compute_live_manifest()
    typer.echo(
        json.dumps(
            {
                "project_slug": resolved_slug,
                "verification_root": str(vault.root),
                "launch_card_path": str(vault.launch_card_path),
                "manifest_hash": manifest.content_hash,
                "app_kind": card.app_kind,
                "fast_checks": [c.name for c in card.fast_check_commands],
                "bwrap_available": probe_bwrap_tmpfs() is not None,
            },
            indent=2,
            ensure_ascii=False,
        )
    )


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
    """Inspect out-of-repo holdout manifest, active cases, pending proposals, and bwrap status."""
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
    proposals = vault.list_proposals()
    typer.echo(
        json.dumps(
            {
                "project_slug": resolved_slug,
                "initialized": True,
                "verification_root": str(vault.root),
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
                "pending_proposals": [
                    {
                        "proposal_id": p.proposal_id,
                        "action": p.action,
                        "case_id": p.case_id,
                        "proposal_hash": p.content_hash,
                        "rationale": p.rationale,
                    }
                    for p in proposals
                ],
            },
            indent=2,
            ensure_ascii=False,
        )
    )


@verify_app.command("approve-holdout")
def approve_holdout_proposal(
    proposal_id: Annotated[str, typer.Argument(help="Pending holdout proposal ID.")],
    proposal_hash: Annotated[
        str,
        typer.Option("--hash", help="Expected SHA-256 proposal content hash."),
    ],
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
    note: Annotated[
        str,
        typer.Option("--note", help="Optional human approval note."),
    ] = "",
) -> None:
    """Explicitly approve and apply a hash-bound holdout add/update/disable proposal."""
    ws = workspace.resolve()
    resolved_slug = _resolve_slug(slug, ws)
    vault = HoldoutVault(resolved_slug, olympus_home=olympus_home)
    try:
        updated_manifest, approval = vault.approve_and_apply_proposal(
            proposal_id,
            expected_proposal_hash=proposal_hash,
            approver="user",
            note=note,
        )
    except (HoldoutGovernanceError, HoldoutVaultError) as exc:
        typer.secho(f"Error: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    typer.echo(
        json.dumps(
            {
                "approved": True,
                "approval_id": approval.approval_id,
                "proposal_id": approval.proposal_id,
                "manifest_version": updated_manifest.version,
                "manifest_hash": updated_manifest.content_hash,
            },
            indent=2,
            ensure_ascii=False,
        )
    )

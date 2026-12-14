"""``olympus memory`` CLI: Nyx local-first context vault, lessons, and recall commands."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Literal, NoReturn, cast

import typer

from olympus.core.global_context import GlobalContextError
from olympus.core.global_store import resolve_olympus_home
from olympus.memory import (
    RECALL_DEFAULT_MAX_CHARS,
    LessonStatus,
    MemoryDocumentKind,
    NyxIndex,
    NyxMemoryError,
    NyxVault,
    build_recall_bundle,
)

memory_app = typer.Typer(
    name="memory",
    help="Nyx: local-first 3-tier Markdown context vault and recall CLI.",
    no_args_is_help=True,
)

HomeOpt = Annotated[
    Path | None,
    typer.Option("--home", help="Override OLYMPUS_HOME directory (defaults to ~/.olympus)."),
]
JsonOpt = Annotated[
    bool,
    typer.Option("--json", help="Emit machine-readable JSON output."),
]

_CLI_ERRORS = (NyxMemoryError, GlobalContextError, ValueError, OSError)


def _fail(exc: Exception) -> NoReturn:
    typer.echo(f"Error: {exc}", err=True)
    raise typer.Exit(code=1) from exc


def _open_vault(home: Path | None) -> tuple[NyxVault, NyxIndex]:
    resolved = resolve_olympus_home(home)
    vault = NyxVault(resolved)
    return vault, NyxIndex(vault)


@memory_app.command("status")
def cmd_status(
    home: HomeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Show Nyx Vault storage paths, budget usage, lesson counts, and index health."""
    try:
        _, index = _open_vault(home)
        snap = index.status()
    except _CLI_ERRORS as exc:
        _fail(exc)

    if as_json:
        typer.echo(json.dumps(snap.model_dump(mode="json"), ensure_ascii=False, indent=2))
        return

    budget_flag = " [OVER RECOMMENDED]" if snap.profile_over_recommended else ""
    typer.echo(f"Nyx Context Dir: {snap.context_dir}")
    typer.echo(
        f"  profile.md: {snap.profile_chars} chars "
        f"(recommended <= {snap.profile_recommended_max_chars}){budget_flag}"
    )
    typer.echo(f"  handoff.md: {snap.handoff_chars} chars")
    typer.echo(
        f"  projects: {snap.project_count} "
        f"({', '.join(snap.project_slugs) if snap.project_slugs else 'none'})"
    )
    typer.echo(f"  lessons: {snap.active_lessons} active, {snap.retired_lessons} retired")
    typer.echo(
        f"  index: backend={snap.index_backend}, docs={snap.indexed_docs}, "
        f"exists={snap.index_exists}"
    )


@memory_app.command("search")
def cmd_search(
    query: Annotated[str, typer.Argument(help="Search query (English and/or CJK).")],
    project: Annotated[
        str | None,
        typer.Option("--project", "-p", help="Filter to global + matching project slug."),
    ] = None,
    kind: Annotated[
        list[str] | None,
        typer.Option("--kind", "-k", help="Filter kinds: profile, project, lesson."),
    ] = None,
    limit: Annotated[int, typer.Option("--limit", "-n", min=1, max=50)] = 5,
    include_retired: Annotated[
        bool,
        typer.Option("--include-retired", help="Include retired lessons in results."),
    ] = False,
    home: HomeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Search Nyx local Markdown truth via SQLite FTS5 / CJK tokenizer."""
    valid_kinds = {"profile", "project", "lesson"}
    parsed_kinds: tuple[MemoryDocumentKind, ...] | None = None
    if kind:
        cleaned = [k.strip().lower() for k in kind if k.strip()]
        invalid = [k for k in cleaned if k not in valid_kinds]
        if invalid:
            _fail(ValueError(f"Unsupported --kind values: {invalid}; use profile/project/lesson."))
        parsed_kinds = tuple(cast(MemoryDocumentKind, k) for k in cleaned)

    try:
        _, index = _open_vault(home)
        hits = index.search(
            query,
            kinds=parsed_kinds,
            project_slug=project,
            include_retired=include_retired,
            limit=limit,
        )
    except _CLI_ERRORS as exc:
        _fail(exc)

    if as_json:
        typer.echo(
            json.dumps(
                [h.model_dump(mode="json") for h in hits],
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    if not hits:
        typer.echo("No matching Nyx memory entries found.")
        return

    for hit in hits:
        scope_tag = f"project:{hit.project_slug}" if hit.project_slug else "global"
        typer.echo(
            f"- [{hit.citation or hit.doc_id}] ({hit.kind}, {scope_tag}, "
            f"status={hit.status}, score={hit.score:.3f}) {hit.title}"
        )
        typer.echo(f"  {hit.snippet}")


@memory_app.command("recall")
def cmd_recall(
    query: Annotated[str, typer.Argument(help="Optional query to rank lessons.")] = "",
    project: Annotated[
        str | None,
        typer.Option("--project", "-p", help="Active project slug for scoped recall."),
    ] = None,
    max_lessons: Annotated[int, typer.Option("--max-lessons", min=1, max=20)] = 5,
    max_chars: Annotated[
        int, typer.Option("--max-chars", min=100, max=16_000)
    ] = RECALL_DEFAULT_MAX_CHARS,
    home: HomeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Preview the bounded Nyx recall bundle injected into Zeus/Hermes prompts."""
    try:
        vault, index = _open_vault(home)
        bundle = build_recall_bundle(
            vault,
            query=query,
            project_slug=project,
            max_lessons=max_lessons,
            max_chars=max_chars,
            index=index,
        )
        rendered = bundle.rendered_lessons_markdown(max_chars=max_chars)
    except _CLI_ERRORS as exc:
        _fail(exc)

    if as_json:
        payload = bundle.model_dump(mode="json")
        payload["rendered_lessons"] = rendered
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    if bundle.profile_snippet:
        typer.echo("## Profile\n" + bundle.profile_snippet + "\n")
    if bundle.project_snippet:
        typer.echo(f"## Project ({bundle.project_slug})\n" + bundle.project_snippet + "\n")
    if rendered:
        typer.echo("## Recalled Nyx Lessons\n" + rendered)
    elif not bundle.profile_snippet and not bundle.project_snippet:
        typer.echo("(Nyx Vault is empty)")


@memory_app.command("add-lesson")
def cmd_add_lesson(
    title: Annotated[str, typer.Option("--title", help="Short lesson title.")],
    trigger: Annotated[str, typer.Option("--trigger", help="When-condition trigger.")],
    rule: Annotated[str, typer.Option("--rule", help="Executable Do/Never rule.")],
    project: Annotated[
        str | None,
        typer.Option("--project", "-p", help="Scope lesson to a project slug (omit for global)."),
    ] = None,
    tag: Annotated[
        list[str] | None,
        typer.Option("--tag", "-t", help="Optional tag (repeatable)."),
    ] = None,
    lesson_id: Annotated[
        str | None,
        typer.Option("--lesson-id", help="Explicit L-YYYYMMDD-<slug> ID to create/update."),
    ] = None,
    grounding_ref: Annotated[
        list[str] | None,
        typer.Option("--grounding-ref", help="Provenance reference (repeatable)."),
    ] = None,
    body: Annotated[str, typer.Option("--body", help="Optional extra notes/evidence.")] = "",
    home: HomeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Create or update a Tier-3 Nyx lesson card in 1 step."""
    try:
        vault, index = _open_vault(home)
        record, path = vault.upsert_lesson(
            title=title,
            trigger=trigger,
            rule=rule,
            lesson_id=lesson_id,
            project_slug=project,
            tags=list(tag or []),
            source="cli",
            grounding_refs=list(grounding_ref or []),
            body=body,
        )
        index.rebuild()
    except _CLI_ERRORS as exc:
        _fail(exc)

    if as_json:
        payload = record.model_dump(mode="json")
        payload["citation"] = record.citation
        payload["path"] = str(path)
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    typer.echo(f"Saved {record.lesson_id} ({record.scope}) -> {path}")


@memory_app.command("list-lessons")
def cmd_list_lessons(
    project: Annotated[
        str | None,
        typer.Option("--project", "-p", help="Filter to global + matching project slug."),
    ] = None,
    status: Annotated[
        Literal["active", "retired", "all"],
        typer.Option("--status", help="Filter lesson status."),
    ] = "active",
    home: HomeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """List Tier-3 Nyx lesson cards."""
    status_filter: LessonStatus | None = None if status == "all" else status
    try:
        vault, _ = _open_vault(home)
        records = vault.list_lessons(status=status_filter, project_slug=project)
    except _CLI_ERRORS as exc:
        _fail(exc)

    if as_json:
        typer.echo(
            json.dumps(
                [r.model_dump(mode="json") for r in records],
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    if not records:
        typer.echo("No lessons found.")
        return

    for item in records:
        scope_tag = f"project:{item.project_slug}" if item.project_slug else "global"
        typer.echo(
            f"- {item.lesson_id} [{item.status}, {scope_tag}] {item.title} — When: {item.trigger}"
        )


@memory_app.command("retire-lesson")
def cmd_retire_lesson(
    lesson_id: Annotated[str, typer.Argument(help="Lesson ID (L-YYYYMMDD-<slug>) to retire.")],
    reason: Annotated[str, typer.Option("--reason", help="Why this lesson is retired.")],
    superseded_by: Annotated[
        str | None,
        typer.Option("--superseded-by", help="Optional replacement lesson ID."),
    ] = None,
    home: HomeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Retire a lesson in-place (never physically deleted)."""
    try:
        vault, index = _open_vault(home)
        retired, path = vault.retire_lesson(
            lesson_id,
            reason=reason,
            superseded_by=superseded_by,
        )
        index.rebuild()
    except _CLI_ERRORS as exc:
        _fail(exc)

    if as_json:
        payload = retired.model_dump(mode="json")
        payload["path"] = str(path)
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    typer.echo(f"Retired {retired.lesson_id} -> {path}")


@memory_app.command("reindex")
def cmd_reindex(
    home: HomeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Rebuild the disposable local FTS5 index from Markdown truth files."""
    try:
        _, index = _open_vault(home)
        receipt = index.rebuild()
    except _CLI_ERRORS as exc:
        _fail(exc)

    if as_json:
        typer.echo(json.dumps(receipt, ensure_ascii=False, indent=2))
        return

    typer.echo(
        f"Rebuilt Nyx index (backend={receipt['backend']}, docs={receipt['indexed_docs']}) "
        f"at {receipt['index_path']}"
    )

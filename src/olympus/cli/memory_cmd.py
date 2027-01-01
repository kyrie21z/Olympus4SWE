"""``olympus memory`` CLI: Nyx local-first context vault, lessons, and recall commands."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Annotated, Literal, NoReturn, cast

import typer

from olympus.core.global_context import GlobalContextError
from olympus.core.global_store import GlobalStore, GlobalStoreError, resolve_olympus_home
from olympus.memory import (
    RECALL_DEFAULT_MAX_CHARS,
    LessonStatus,
    MemoryDocumentKind,
    NyxDreamer,
    NyxIndex,
    NyxMemoryError,
    NyxVault,
    RetrievalMode,
    RetrievalSource,
    build_gated_recall_bundle,
    build_recall_bundle,
    hybrid_search,
    list_dream_reports,
    verify_vault,
)
from olympus.providers.base import ProviderError
from olympus.providers.factory import build_provider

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

_CLI_ERRORS = (
    NyxMemoryError,
    GlobalContextError,
    GlobalStoreError,
    ProviderError,
    sqlite3.Error,
    ValueError,
    OSError,
)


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
    query: Annotated[str, typer.Argument(help="Search query (English, CJK, or regex).")],
    project: Annotated[
        str | None,
        typer.Option("--project", "-p", help="Filter to global + matching project slug."),
    ] = None,
    source: Annotated[
        Literal["memory", "transcripts", "all"],
        typer.Option(
            "--source",
            "-s",
            help="Search summarized Markdown 'memory', raw 'transcripts', or 'all'.",
        ),
    ] = "memory",
    mode: Annotated[
        list[str] | None,
        typer.Option(
            "--mode",
            "-m",
            help=(
                "Retrieval mode(s) to fuse via RRF: fts5, grep, vector, "
                "signature, bm25, bge_uds (repeatable)."
            ),
        ),
    ] = None,
    regex: Annotated[
        bool,
        typer.Option("--regex", help="Interpret query as a regex for the grep path."),
    ] = False,
    kind: Annotated[
        list[str] | None,
        typer.Option("--kind", "-k", help="Filter kinds: profile, project, lesson, transcript."),
    ] = None,
    limit: Annotated[int, typer.Option("--limit", "-n", min=1, max=50)] = 8,
    include_retired: Annotated[
        bool,
        typer.Option("--include-retired", help="Include retired lessons in results."),
    ] = False,
    home: HomeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Search Nyx memory and/or raw transcripts via 3-way hybrid RRF (FTS5 + grep + vector)."""
    valid_kinds = {"profile", "project", "lesson", "transcript"}
    parsed_kinds: tuple[MemoryDocumentKind, ...] | None = None
    if kind:
        cleaned = [k.strip().lower() for k in kind if k.strip()]
        invalid = [k for k in cleaned if k not in valid_kinds]
        if invalid:
            _fail(
                ValueError(
                    f"Unsupported --kind values: {invalid}; use profile/project/lesson/transcript."
                )
            )
        parsed_kinds = tuple(cast(MemoryDocumentKind, k) for k in cleaned)

    valid_modes = {"fts5", "grep", "vector", "signature", "bm25", "bge_uds"}
    parsed_modes: tuple[RetrievalMode, ...] | None = None
    if mode:
        cleaned_modes = [m.strip().lower() for m in mode if m.strip()]
        invalid_modes = [m for m in cleaned_modes if m not in valid_modes]
        if invalid_modes:
            _fail(
                ValueError(
                    f"Unsupported --mode values: {invalid_modes}; "
                    "use fts5/grep/vector/signature/bm25/bge_uds."
                )
            )
        parsed_modes = tuple(cast(RetrievalMode, m) for m in cleaned_modes)

    parsed_sources: tuple[RetrievalSource, ...] = (
        ("memory", "transcripts") if source == "all" else (source,)
    )

    try:
        vault, index = _open_vault(home)
        hits = hybrid_search(
            vault,
            query,
            sources=parsed_sources,
            modes=parsed_modes,
            kinds=parsed_kinds,
            project_slug=project,
            include_retired=include_retired,
            regex=regex,
            limit=limit,
            index=index,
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
        typer.echo("No matching Nyx memory or transcript entries found.")
        return

    for hit in hits:
        scope_tag = f"project:{hit.project_slug}" if hit.project_slug else "global"
        via = "+".join(hit.matched_by) if hit.matched_by else "fts5"
        typer.echo(
            f"- [{hit.citation or hit.doc_id}] ({hit.source}/{hit.kind}, {scope_tag}, "
            f"via={via}, score={hit.score:.4f}) {hit.title}"
        )
        typer.echo(f"  {hit.snippet}")


@memory_app.command("recall")
def cmd_recall(
    query: Annotated[str, typer.Argument(help="Optional query to test L0/L1 gated recall.")] = "",
    project: Annotated[
        str | None,
        typer.Option("--project", "-p", help="Active project slug for scoped recall."),
    ] = None,
    gated: Annotated[
        bool,
        typer.Option(
            "--gated/--no-gate",
            help="Use L0/L1 retrieval gate (default) or raw ungated recall bundle.",
        ),
    ] = True,
    has_open_escalations: Annotated[
        bool,
        typer.Option("--open-escalations", help="Simulate pending escalations for L1 gating."),
    ] = False,
    max_lessons: Annotated[int, typer.Option("--max-lessons", min=1, max=20)] = 5,
    max_chars: Annotated[
        int, typer.Option("--max-chars", min=100, max=16_000)
    ] = RECALL_DEFAULT_MAX_CHARS,
    home: HomeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Preview the bounded Nyx recall bundle (L0 map + L1 gate) injected into prompts."""
    try:
        vault, index = _open_vault(home)
        if gated:
            bundle = build_gated_recall_bundle(
                vault,
                query=query,
                has_open_escalations=has_open_escalations,
                project_slug=project,
                max_lessons=max_lessons,
                max_chars=max_chars,
                index=index,
            )
            bundle = bundle.model_copy(
                update={
                    "profile_snippet": vault.read_profile(max_chars=2_000).strip(),
                    "project_snippet": (
                        vault.read_project(bundle.project_slug, max_chars=2_000).strip()
                        if bundle.project_slug
                        else ""
                    ),
                }
            )
        else:
            bundle = build_recall_bundle(
                vault,
                query=query,
                project_slug=project,
                max_lessons=max_lessons,
                max_chars=max_chars,
                index=index,
            )
        rendered = bundle.rendered_lessons_markdown(max_chars=max_chars)
        rendered_tx = bundle.rendered_transcripts_markdown(max_chars=max_chars)
    except _CLI_ERRORS as exc:
        _fail(exc)

    if as_json:
        payload = bundle.model_dump(mode="json")
        payload["rendered_lessons"] = rendered
        payload["rendered_transcripts"] = rendered_tx
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    if bundle.gate_decision is not None:
        gd = bundle.gate_decision
        typer.echo(
            f"L1 Gate: should_retrieve={gd.should_retrieve} (reason={gd.reason}, "
            f"top_score={gd.top_score:.4f})\n"
        )
    if bundle.profile_snippet:
        typer.echo("## Profile\n" + bundle.profile_snippet + "\n")
    if bundle.project_snippet:
        typer.echo(f"## Project ({bundle.project_slug})\n" + bundle.project_snippet + "\n")
    if bundle.lessons_map_snippet:
        typer.echo("## L0 Lessons Map\n" + bundle.lessons_map_snippet + "\n")
    if rendered:
        typer.echo("## Recalled Nyx Lessons\n" + rendered + "\n")
    if rendered_tx:
        typer.echo("## Recalled Raw Transcripts\n" + rendered_tx)
    if not (
        bundle.profile_snippet
        or bundle.project_snippet
        or bundle.lessons_map_snippet
        or rendered
        or rendered_tx
    ):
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


@memory_app.command("verify")
def cmd_verify(
    strict_budget: Annotated[
        bool,
        typer.Option(
            "--strict-budget",
            help="Fail verification if profile.md exceeds recommended 2,000-char hot-path budget.",
        ),
    ] = False,
    home: HomeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Run deterministic verify_memory integrity, secret-leak, and budget checks."""
    try:
        vault, _ = _open_vault(home)
        report = verify_vault(vault, strict_profile_budget=strict_budget)
    except _CLI_ERRORS as exc:
        _fail(exc)

    if as_json:
        typer.echo(json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2))
    else:
        status = "PASS" if report.passed else "FAIL"
        typer.echo(
            f"Nyx Verify: {status} (files={report.checked_files}, "
            f"active={report.active_lessons}, retired={report.retired_lessons}, "
            f"profile_chars={report.profile_chars})"
        )
        for err in report.errors:
            typer.echo(f"  [ERROR] {err.code} ({err.path}): {err.message}")
        for warn in report.warnings:
            typer.echo(f"  [WARN]  {warn.code} ({warn.path}): {warn.message}")

    if not report.passed:
        raise typer.Exit(code=1)


@memory_app.command("override")
def cmd_override(
    escalation_id: Annotated[str, typer.Argument(help="Escalation ID whose Zeus ruling to flag.")],
    reason: Annotated[str, typer.Option("--reason", help="Why Zeus's ruling was wrong.")],
    preferred_rule: Annotated[
        str,
        typer.Option(
            "--preferred-rule",
            help="Optional replacement Do/Never rule for Nyx Dream to codify.",
        ),
    ] = "",
    project: Annotated[
        str | None,
        typer.Option("--project", "-p", help="Optional fallback project slug if not in global.db."),
    ] = None,
    grounding_ref: Annotated[
        list[str] | None,
        typer.Option(
            "--grounding-ref",
            help="Optional fallback grounding ref(s) if escalation is not in global.db.",
        ),
    ] = None,
    home: HomeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Record a user override of a Zeus ruling so Nyx Dream fixes or retires the source rule."""
    try:
        vault, _ = _open_vault(home)
        resolved_project = project
        resolved_source: str | None = None
        original_ruling = ""
        resolved_refs: list[str] = list(grounding_ref or [])

        global_db = vault.olympus_home / "global.db"
        if global_db.is_file() and not global_db.is_symlink():
            gstore = GlobalStore(global_db, read_only=True)
            packet = gstore.find_escalation(escalation_id)
            if packet is not None:
                resolved_source = packet.resolution_source
                original_ruling = str(
                    packet.ruling_payload.get("ruling_message") or packet.question_summary
                ).strip()
                if not resolved_refs:
                    resolved_refs = list(packet.grounding_refs)
                if resolved_project is None and packet.project_id:
                    proj = gstore.find_project(packet.project_id)
                    if proj is not None:
                        resolved_project = proj.slug

        record, path = vault.record_ruling_override(
            escalation_id=escalation_id,
            user_reason=reason,
            preferred_rule=preferred_rule,
            project_slug=resolved_project,
            original_resolution_source=resolved_source,
            original_ruling=original_ruling,
            original_grounding_refs=resolved_refs,
        )
    except _CLI_ERRORS as exc:
        _fail(exc)

    if as_json:
        payload = record.model_dump(mode="json")
        payload["path"] = str(path)
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    typer.echo(
        f"Recorded override {record.override_id} for {record.escalation_id} -> {path}"
    )


@memory_app.command("dream")
def cmd_dream(
    lookback_days: Annotated[int, typer.Option("--lookback-days", min=1, max=365)] = 7,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Validate plan without modifying Markdown files."),
    ] = False,
    no_llm: Annotated[
        bool,
        typer.Option(
            "--no-llm",
            help="Run strictly deterministic consolidation without calling any LLM provider.",
        ),
    ] = False,
    ignore_watermark: Annotated[
        bool,
        typer.Option("--ignore-watermark", help="Ignore prior dream watermark cursor."),
    ] = False,
    max_signals: Annotated[int, typer.Option("--max-signals", min=1, max=200)] = 40,
    provider: Annotated[
        str,
        typer.Option("--provider", help="Provider ID or 'auto' (ignored when --no-llm is set)."),
    ] = "auto",
    model: Annotated[str | None, typer.Option("--model", help="Override LLM model name.")] = None,
    base_url: Annotated[
        str | None,
        typer.Option("--base-url", help="Override OpenAI-compatible/Anthropic base URL."),
    ] = None,
    home: HomeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Run offline Nyx Dream consolidation with mandatory FB-xx triage and rollback gate."""
    try:
        vault, index = _open_vault(home)
        llm = None if no_llm else build_provider(provider=provider, model=model, base_url=base_url)
        dreamer = NyxDreamer(vault, provider=llm, index=index)
        report = dreamer.run(
            lookback_days=lookback_days,
            ignore_watermark=ignore_watermark,
            max_signals=max_signals,
            dry_run=dry_run,
        )
    except _CLI_ERRORS as exc:
        _fail(exc)

    if as_json:
        typer.echo(json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2))
    else:
        typer.echo(
            f"Nyx Dream [{report.status}] ({report.mode}, signals={report.signals_harvested}, "
            f"fb={report.fb_signals_count}, upserts={len(report.upserted_lesson_ids)}, "
            f"retires={len(report.retired_lesson_ids)})"
        )
        if report.summary:
            typer.echo(f"  {report.summary}")
        if report.rollback_reason:
            typer.echo(f"  Rollback reason: {report.rollback_reason}", err=True)

    if report.status == "rolled_back":
        raise typer.Exit(code=1)


@memory_app.command("dream-history")
def cmd_dream_history(
    limit: Annotated[int, typer.Option("--limit", "-n", min=1, max=100)] = 10,
    home: HomeOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """List recent Nyx Dream consolidation audit reports."""
    try:
        vault, _ = _open_vault(home)
        reports = list_dream_reports(vault, limit=limit)
    except _CLI_ERRORS as exc:
        _fail(exc)

    if as_json:
        typer.echo(
            json.dumps(
                [r.model_dump(mode="json") for r in reports],
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    if not reports:
        typer.echo("No Nyx Dream runs recorded yet.")
        return

    for item in reports:
        typer.echo(
            f"- {item.dream_id} [{item.status}, {item.mode}] {item.started_at} "
            f"signals={item.signals_harvested} fb={item.fb_signals_count} "
            f"upserts={len(item.upserted_lesson_ids)} retires={len(item.retired_lesson_ids)}"
        )

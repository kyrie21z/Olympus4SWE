"""FastAPI router exposing deterministic Git & GitHub PR/CI status and controlled actions.

Mounted under ``/api/projects/{slug}/github/...`` in ``olympus.web.server``.
Delegates all CLI execution, WSL D-Bus protection, TTL caching, and write guardrails
to ``olympus.harness.git_github.GitHubProjectService``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from olympus.core.global_store import GlobalStore
from olympus.harness.git_github import (
    GitHubActionGuardError,
    GitHubActionRequest,
    GitHubActionResponse,
    GitHubProjectService,
    ProjectGitHubStatus,
    PullRequestChecksResponse,
)
from olympus.web.schemas import ErrorResponse

_SAFE_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def _error_json(status_code: int, *, code: str, detail: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=ErrorResponse(error=detail, error_code=code).model_dump(mode="json"),
    )


def _validate_slug(slug: str) -> str | None:
    cleaned = slug.strip()
    if not cleaned or not _SAFE_SLUG_RE.match(cleaned):
        return None
    return cleaned


def make_project_root_resolver(
    *,
    olympus_home: Path,
    workspace_root: Path,
    list_workspaces: Callable[[], Sequence[Mapping[str, Any]]] | None = None,
) -> Callable[[str], Path | None]:
    """Resolve a project slug to its local repository root path."""

    def _resolve(slug: str) -> Path | None:
        cleaned = _validate_slug(slug)
        if cleaned is None:
            return None

        global_db = olympus_home / "global.db"
        if global_db.is_file():
            store = GlobalStore(global_db, read_only=True)
            project = store.find_project(cleaned)
            if project is not None and project.root_path:
                return Path(project.root_path)

        if list_workspaces is not None:
            try:
                for ws in list_workspaces():
                    ws_id = str(ws.get("workspace_id") or "").strip()
                    ws_name = str(ws.get("name") or "").strip()
                    ws_root = str(ws.get("root_path") or "").strip()
                    if ws_root and (ws_id == cleaned or ws_name == cleaned):
                        return Path(ws_root)
            except Exception:
                pass

        if workspace_root.name == cleaned:
            return workspace_root

        return None

    return _resolve


def build_git_pr_router(
    *,
    resolve_project_root: Callable[[str], Path | None],
    github_service: GitHubProjectService | None = None,
) -> APIRouter:
    """Create the ``/api/projects/{slug}/github/*`` FastAPI router."""
    router = APIRouter(tags=["github"])
    service = github_service or GitHubProjectService()

    error_responses: dict[int | str, dict[str, Any]] = {
        400: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    }

    @router.get(
        "/api/projects/{slug}/github/status",
        response_model=ProjectGitHubStatus,
        responses=error_responses,
    )
    def get_project_github_status(
        slug: str,
        refresh: bool = Query(default=False),
    ) -> ProjectGitHubStatus | JSONResponse:
        cleaned = _validate_slug(slug)
        if cleaned is None:
            return _error_json(
                400, code="invalid_project_slug", detail=f"Invalid project slug: {slug!r}"
            )
        repo_root = resolve_project_root(cleaned)
        if repo_root is None:
            return _error_json(
                404, code="project_not_found", detail=f"Project {cleaned!r} not found"
            )
        return service.get_status(
            project_slug=cleaned,
            repo_root=repo_root,
            refresh=refresh,
        )

    @router.get(
        "/api/projects/{slug}/github/pulls/{number}/checks",
        response_model=PullRequestChecksResponse,
        responses=error_responses,
    )
    def get_project_pr_checks(
        slug: str,
        number: int,
        refresh: bool = Query(default=False),
    ) -> PullRequestChecksResponse | JSONResponse:
        cleaned = _validate_slug(slug)
        if cleaned is None:
            return _error_json(
                400, code="invalid_project_slug", detail=f"Invalid project slug: {slug!r}"
            )
        repo_root = resolve_project_root(cleaned)
        if repo_root is None:
            return _error_json(
                404, code="project_not_found", detail=f"Project {cleaned!r} not found"
            )
        try:
            return service.get_pr_checks(
                project_slug=cleaned,
                repo_root=repo_root,
                pr_number=number,
                refresh=refresh,
            )
        except GitHubActionGuardError as exc:
            return _error_json(exc.status_code, code=exc.code, detail=exc.detail)

    @router.post(
        "/api/projects/{slug}/github/actions",
        response_model=GitHubActionResponse,
        responses=error_responses,
    )
    def run_project_github_action(
        slug: str,
        payload: GitHubActionRequest,
    ) -> GitHubActionResponse | JSONResponse:
        cleaned = _validate_slug(slug)
        if cleaned is None:
            return _error_json(
                400, code="invalid_project_slug", detail=f"Invalid project slug: {slug!r}"
            )
        repo_root = resolve_project_root(cleaned)
        if repo_root is None:
            return _error_json(
                404, code="project_not_found", detail=f"Project {cleaned!r} not found"
            )
        try:
            return service.run_action(
                project_slug=cleaned,
                repo_root=repo_root,
                payload=payload,
            )
        except GitHubActionGuardError as exc:
            return _error_json(exc.status_code, code=exc.code, detail=exc.detail)

    return router


__all__ = [
    "build_git_pr_router",
    "make_project_root_resolver",
]

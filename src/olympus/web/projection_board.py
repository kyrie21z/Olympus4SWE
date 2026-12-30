"""Run summaries, Pantheon aggregation, and federated workspace board projections."""

from __future__ import annotations

import sqlite3
from collections.abc import (
    Mapping,
    Sequence,
)
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from olympus.core.contracts import ApprovalTarget
from olympus.core.store import (
    NotFoundError,
    RunStore,
)
from olympus.graph.progress import (
    PANTHEON_SEATS,
    build_workflow_view,
    classify_run_board,
)
from olympus.web.projection_common import (
    _build_hermes_workers,
    _derive_effective_run_status,
    _iso_sort_timestamp,
)
from olympus.web.projection_timeline import _build_stage_pipeline


def _resolve_workspace_meta(
    store: RunStore,
    snap: Mapping[str, Any],
    workspaces: Mapping[str, Mapping[str, Any]] | None,
    workspaces_by_root: Mapping[str, Mapping[str, Any]] | None,
) -> tuple[str | None, str]:
    workspace_id = snap.get("workspace_id")
    if isinstance(workspace_id, str) and workspace_id:
        workspace = workspaces.get(workspace_id) if workspaces is not None else None
        if workspace is None:
            workspace = store.get_workspace(workspace_id)
        if workspace is not None:
            return str(workspace["workspace_id"]), str(workspace["name"])
    root = snap.get("workspace_root")
    if isinstance(root, str) and root.strip():
        canonical = store.canonical_root(root)
        matched = (
            workspaces_by_root.get(canonical)
            if workspaces_by_root is not None
            else store.get_workspace_by_root(canonical)
        )
        if matched is not None:
            return str(matched["workspace_id"]), str(matched["name"])
        return None, Path(root).name or "Workspace"
    return None, "Unassigned"


def build_run_summary(
    store: RunStore,
    run_id: str,
    *,
    workspaces: Mapping[str, Mapping[str, Any]] | None = None,
    workspaces_by_root: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Derive one Oracle Board card from the canonical deterministic classifier."""
    snap = store.get_run(run_id, include_approval_baselines=True)
    events = store.list_events(run_id, after_seq=0)
    approved = snap["artifact_approved"]
    workflow_name = str(snap.get("workflow_name") or "product_blueprint")
    workflow_view = build_workflow_view(
        workflow_name,
        events,
        snap["status"],
        spec_approved=approved[ApprovalTarget.GOAL_SPEC],
        design_approved=approved[ApprovalTarget.DESIGN_SPEC],
        plan_approved=approved[ApprovalTarget.TASK_PLAN],
    )
    stage_pipeline = _build_stage_pipeline(
        snap,
        approved[ApprovalTarget.GOAL_SPEC],
        approved[ApprovalTarget.TASK_PLAN],
        approved[ApprovalTarget.DESIGN_SPEC],
        stop_after=workflow_view.get("stop_after"),
        workflow_view=workflow_view,
    )
    hermes_workers = _build_hermes_workers(store, run_id, workflow_name=workflow_name)
    effective_status = _derive_effective_run_status(
        snap["status"],
        workflow_view=workflow_view,
        stage_pipeline=stage_pipeline,
        hermes_workers=hermes_workers,
    )
    effective_snap = (
        snap if effective_status == snap["status"] else {**snap, "status": effective_status}
    )
    state = classify_run_board(effective_snap, events, workflow_view=workflow_view)
    resolved_ws_id, resolved_ws_name = _resolve_workspace_meta(
        store, snap, workspaces, workspaces_by_root
    )
    return {
        "run_id": str(snap["run_id"]),
        "title": str(snap["title"]),
        "mode": snap["mode"].value,
        "status": effective_status.value,
        "state_revision": int(snap["state_revision"]),
        "workflow_name": str(snap.get("workflow_name") or "product_blueprint"),
        "created_at": str(snap["created_at"]),
        "updated_at": str(snap["updated_at"]),
        "workspace_id": resolved_ws_id,
        "workspace_name": resolved_ws_name,
        "workspace_mode": str(snap.get("workspace_mode") or "brownfield"),
        "task_type": str(snap.get("task_type") or "feature"),
        "ball_holder": state.ball_holder,
        "active_god": state.active_god,
        "pending_action": state.pending_action,
        "worktree_branch": state.worktree_branch,
        "status_badge": state.status_badge,
        "is_archived": state.is_archived,
    }


def aggregate_pantheon(runs: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    seats: list[dict[str, Any]] = []
    for god, role_label in PANTHEON_SEATS:
        held = [
            run
            for run in runs
            if run["active_god"] == god and run["ball_holder"] in ("agent", "human")
        ]
        active_count = sum(1 for run in held if run["ball_holder"] == "agent")
        waiting_count = sum(1 for run in held if run["ball_holder"] == "human")
        seats.append(
            {
                "god": god,
                "role_label": role_label,
                "state": (
                    "waiting_on_human"
                    if waiting_count > 0
                    else ("working" if active_count > 0 else "idle")
                ),
                "active_count": active_count,
                "waiting_count": waiting_count,
                "oracle_ids": [str(run["run_id"]) for run in held],
            }
        )
    return seats


@dataclass(frozen=True)
class FederatedWorkspaceIndex:
    """Canonical workspace directory merged across root and federated project stores."""

    workspaces: tuple[dict[str, Any], ...]
    by_id: dict[str, dict[str, Any]]
    by_root: dict[str, dict[str, Any]]
    aliases_by_canonical_id: dict[str, frozenset[str]]


def build_federated_workspace_index(
    stores: Sequence[RunStore],
    *,
    fallback_workspaces: Sequence[Mapping[str, Any]] = (),
) -> FederatedWorkspaceIndex:
    """Merge workspaces across stores by canonical ``root_path`` (earlier store wins)."""
    canonical_list: list[dict[str, Any]] = []
    by_root: dict[str, dict[str, Any]] = {}
    by_id: dict[str, dict[str, Any]] = {}
    aliases: dict[str, set[str]] = {}

    def _ingest(item: Mapping[str, Any]) -> None:
        ws_id = str(item.get("workspace_id") or "").strip()
        raw_root = str(item.get("root_path") or "").strip()
        if not ws_id or not raw_root:
            return
        canonical_root = RunStore.canonical_root(raw_root)
        existing = by_root.get(canonical_root)
        if existing is None:
            if ws_id in by_id:
                return
            entry: dict[str, Any] = {
                "workspace_id": ws_id,
                "name": str(item.get("name") or Path(canonical_root).name or "workspace"),
                "root_path": canonical_root,
                "is_git_repo": bool(item.get("is_git_repo", False)),
                "default_branch": item.get("default_branch"),
                "created_at": str(item.get("created_at") or ""),
                "updated_at": str(item.get("updated_at") or ""),
            }
            canonical_list.append(entry)
            by_root[canonical_root] = entry
            by_id[ws_id] = entry
            aliases[ws_id] = {ws_id}
            return
        canonical_id = str(existing["workspace_id"])
        by_id.setdefault(ws_id, existing)
        aliases[canonical_id].add(ws_id)

    for idx, current_store in enumerate(stores):
        try:
            workspace_rows = current_store.list_workspaces()
        except sqlite3.Error:
            if idx == 0:
                raise
            continue
        for item in workspace_rows:
            _ingest(item)

    for fallback_item in fallback_workspaces:
        _ingest(fallback_item)

    return FederatedWorkspaceIndex(
        workspaces=tuple(canonical_list),
        by_id=by_id,
        by_root=by_root,
        aliases_by_canonical_id={k: frozenset(v) for k, v in aliases.items()},
    )


def _row_matches_workspace_filter(
    row: Mapping[str, Any],
    *,
    requested_workspace_id: str,
    target_workspace: Mapping[str, Any] | None,
    accepted_ids: frozenset[str],
) -> bool:
    row_ws_id = row.get("workspace_id")
    if isinstance(row_ws_id, str) and row_ws_id:
        if target_workspace is None:
            return row_ws_id == requested_workspace_id
        return row_ws_id in accepted_ids
    if target_workspace is None:
        return False
    row_root = row.get("workspace_root")
    if not isinstance(row_root, str) or not row_root.strip():
        return False
    return RunStore.canonical_root(row_root) == str(target_workspace["root_path"])


def build_board_payload(
    store: RunStore,
    *,
    limit: int | None = 50,
    workspace_id: str | None = None,
    workspace_mode: str | None = None,
    task_type: str | None = None,
    ball_holder: str | None = None,
    include_archived: bool = False,
    extra_stores: Sequence[RunStore] = (),
    fallback_workspaces: Sequence[Mapping[str, Any]] = (),
    workspace_index: FederatedWorkspaceIndex | None = None,
) -> dict[str, Any]:
    all_stores: tuple[RunStore, ...] = (store, *extra_stores)
    ws_index = (
        workspace_index
        if workspace_index is not None
        else build_federated_workspace_index(
            all_stores, fallback_workspaces=fallback_workspaces
        )
    )
    target_ws = ws_index.by_id.get(workspace_id) if workspace_id is not None else None
    accepted_ids: frozenset[str] = (
        ws_index.aliases_by_canonical_id.get(str(target_ws["workspace_id"]), frozenset())
        if target_ws is not None
        else frozenset()
    )
    active_workspace_id = (
        str(target_ws["workspace_id"]) if target_ws is not None else workspace_id
    )

    seen_run_ids: set[str] = set()
    ordered_entries: list[tuple[int, int, dict[str, Any]]] = []
    for store_idx, current_store in enumerate(all_stores):
        try:
            rows = current_store.list_runs(
                limit=None,
                workspace_id=workspace_id if len(all_stores) == 1 and target_ws is None else None,
                workspace_mode=workspace_mode,
                task_type=task_type,
                include_archived=include_archived,
            )
        except sqlite3.Error:
            if store_idx == 0:
                raise
            continue
        for row_idx, row in enumerate(rows):
            run_id = str(row["run_id"])
            if run_id in seen_run_ids:
                continue
            seen_run_ids.add(run_id)
            if workspace_id is not None and not _row_matches_workspace_filter(
                row,
                requested_workspace_id=workspace_id,
                target_workspace=target_ws,
                accepted_ids=accepted_ids,
            ):
                continue
            try:
                summary = build_run_summary(
                    current_store,
                    run_id,
                    workspaces=ws_index.by_id,
                    workspaces_by_root=ws_index.by_root,
                )
            except NotFoundError:
                continue
            except sqlite3.Error:
                if store_idx == 0:
                    raise
                continue
            ordered_entries.append((store_idx, row_idx, summary))

    if len(all_stores) > 1:
        ordered_entries.sort(
            key=lambda item: (
                _iso_sort_timestamp(item[2].get("updated_at")),
                _iso_sort_timestamp(item[2].get("created_at")),
                -item[0],
                -item[1],
            ),
            reverse=True,
        )

    summaries = [item[2] for item in ordered_entries]
    pending_ruling_total = sum(
        1 for summary in summaries if summary["ball_holder"] == "human"
    )
    runs = [
        summary
        for summary in summaries
        if ball_holder is None or summary["ball_holder"] == ball_holder
    ]
    if limit is not None:
        cap = max(limit, 0)
        if ball_holder is None and cap > 0:
            active_runs = [
                item for item in runs if item["ball_holder"] in ("human", "agent")
            ]
            done_runs = [
                item for item in runs if item["ball_holder"] not in ("human", "agent")
            ]
            remaining = max(cap - len(active_runs), 0)
            runs = [*active_runs, *done_runs[:remaining]]
        else:
            runs = runs[:cap]
    return {
        "ok": True,
        "runs": runs,
        "default_run_id": runs[0]["run_id"] if runs else None,
        "pantheon": aggregate_pantheon(summaries),
        "pending_ruling_total": pending_ruling_total,
        "active_workspace_id": active_workspace_id,
    }


def build_workspace_counts(
    store: RunStore,
    *,
    extra_stores: Sequence[RunStore] = (),
    fallback_workspaces: Sequence[Mapping[str, Any]] = (),
    workspace_index: FederatedWorkspaceIndex | None = None,
) -> dict[str, dict[str, int]]:
    """Count active/waiting Oracles per canonical workspace via the same classifier."""
    all_stores: tuple[RunStore, ...] = (store, *extra_stores)
    ws_index = (
        workspace_index
        if workspace_index is not None
        else build_federated_workspace_index(
            all_stores, fallback_workspaces=fallback_workspaces
        )
    )
    counts = {
        str(workspace["workspace_id"]): {
            "active_oracle_count": 0,
            "pending_ruling_count": 0,
        }
        for workspace in ws_index.workspaces
    }
    board = build_board_payload(
        store,
        limit=None,
        include_archived=False,
        extra_stores=extra_stores,
        fallback_workspaces=fallback_workspaces,
        workspace_index=ws_index,
    )
    for run in board["runs"]:
        workspace_id = run["workspace_id"]
        if not isinstance(workspace_id, str) or workspace_id not in counts:
            continue
        if run["ball_holder"] == "agent":
            counts[workspace_id]["active_oracle_count"] += 1
        elif run["ball_holder"] == "human":
            counts[workspace_id]["pending_ruling_count"] += 1
    return counts

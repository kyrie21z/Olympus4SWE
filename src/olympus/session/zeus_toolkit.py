"""Deterministic 11-tool control-plane executor (ZeusToolkit) for Global Zeus."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from olympus.core.contracts import (
    DelegationRecord,
    ProjectRecord,
    new_id,
)
from olympus.core.global_context import (
    ContextWriteMode,
    GlobalContextError,
)
from olympus.core.global_contracts import (
    EscalationPacket,
    EscalationRuling,
    SymmetricOption,
    fence_untrusted_data,
    format_symmetric_user_card,
    format_user_escalation_notice,
)
from olympus.core.global_store import (
    GlobalStoreError,
)
from olympus.core.provisioning_rules import ProvisioningValidationError
from olympus.memory import (
    DEFAULT_HYBRID_MODES,
    NyxMemoryError,
    RetrievalMode,
    RetrievalSource,
    hybrid_search,
)
from olympus.providers.base import ToolSpec, canonical_tool_specs
from olympus.session.hermes import (
    active_delegation_scope,
)
from olympus.session.provisioning import (
    ProjectProvisionError,
    ScaffoldKind,
)
from olympus.session.zeus_contracts import (
    ZEUS_TOOL_NAMES,
    ProjectBoundCallback,
    _build_handoff_command,
    _detect_registered_project_hijack,
    _resolve_excluded_archived_slugs,
    build_zeus_tool_specs,
)

if TYPE_CHECKING:
    from olympus.session.zeus import ZeusService


class ZeusToolkit:
    """Deterministic control plane exposed to Global Zeus during a single turn."""

    def __init__(
        self,
        *,
        service: ZeusService,
        thread_id: str,
        user_message_id: str,
        on_project_bound: ProjectBoundCallback | None = None,
        initial_project: ProjectRecord | None = None,
        initial_routing_source: str | None = None,
        initial_routing_reason: str | None = None,
    ) -> None:
        self._service = service
        self._thread_id = thread_id
        self._user_message_id = user_message_id
        self._on_project_bound = on_project_bound
        self.bound_project: ProjectRecord | None = initial_project
        self.routing_source: str | None = initial_routing_source
        self.routing_reason: str | None = initial_routing_reason
        self.delegations: list[DelegationRecord] = []
        self.tool_trace: list[dict[str, Any]] = []
        self._awaiting_user_by_project: dict[str, str] = {}
        self._state_lock = threading.RLock()
        self._specs = self._build_specs()

    def _build_specs(self) -> dict[str, ToolSpec]:
        return build_zeus_tool_specs()


    def tool_specs(self) -> list[ToolSpec]:
        return canonical_tool_specs(list(self._specs.values()))

    def execute(self, name: str, arguments: Mapping[str, Any]) -> str:
        if name not in ZEUS_TOOL_NAMES:
            payload: dict[str, Any] = {
                "ok": False,
                "error": f"Unknown or forbidden Zeus tool: {name!r}.",
            }
            self._record_trace(name, arguments, ok=False, summary=payload["error"])
            return json.dumps(payload, ensure_ascii=False)

        args = dict(arguments) if isinstance(arguments, Mapping) else {}
        handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "list_projects": self._exec_list_projects,
            "get_project_status": self._exec_get_project_status,
            "bind_project_context": self._exec_bind_project_context,
            "create_project": self._exec_create_project,
            "manage_project": self._exec_manage_project,
            "delegate_to_project": self._exec_delegate_to_project,
            "get_delegation_receipt": self._exec_get_delegation_receipt,
            "update_global_context": self._exec_update_global_context,
            "recall_memory": self._exec_recall_memory,
            "run_general_task": self._exec_run_general_task,
            "resolve_escalation": self._exec_resolve_escalation,
        }
        try:
            result = handlers[name](args)
        except (
            GlobalStoreError,
            GlobalContextError,
            ProvisioningValidationError,
            ProjectProvisionError,
            sqlite3.Error,
            ValueError,
            OSError,
        ) as exc:
            result = {"ok": False, "error": str(exc)}

        ok = bool(result.get("ok", False))
        summary = str(result.get("error") or result.get("summary") or name)[:200]
        self._record_trace(name, args, ok=ok, summary=summary)
        return json.dumps(result, ensure_ascii=False)

    def record_rejected_tool_calls(
        self,
        tool_calls: Sequence[Any],
        *,
        reason: str,
    ) -> None:
        for tc in tool_calls:
            name = str(getattr(tc, "name", "") or "")
            raw_args = getattr(tc, "arguments", {})
            args = dict(raw_args) if isinstance(raw_args, Mapping) else {}
            if name not in ZEUS_TOOL_NAMES:
                summary = f"Unknown or forbidden Zeus tool: {name!r} ({reason})."
            else:
                summary = f"Rejected tool call {name!r}: {reason}"
            self._record_trace(name, args, ok=False, summary=summary[:200])

    def _record_trace(
        self,
        name: str,
        arguments: Mapping[str, Any],
        *,
        ok: bool,
        summary: str,
    ) -> None:
        with self._state_lock:
            self.tool_trace.append(
                {
                    "tool": name,
                    "arguments": dict(arguments),
                    "ok": ok,
                    "summary": summary,
                }
            )

    def _exec_list_projects(self, args: dict[str, Any]) -> dict[str, Any]:
        include_archived = bool(args.get("include_archived", False))
        digests = self._service.provisioner.list_projects_with_counts(
            include_archived=include_archived
        )
        items = [
            {
                "project_id": d.project.project_id,
                "slug": d.project.slug,
                "name": d.project.name,
                "status": d.project.status,
                "root_path": d.project.root_path,
                "default_workspace_mode": d.project.default_workspace_mode,
                "counts": d.counts.model_dump(mode="json"),
                "state_db_error": d.state_db_error,
            }
            for d in digests
        ]
        return {"ok": True, "projects": items, "summary": f"Found {len(items)} project(s)."}

    def _exec_bind_project_context(self, args: dict[str, Any]) -> dict[str, Any]:
        ref = str(args.get("project_ref") or "").strip()
        reason = " ".join(str(args.get("reason") or "").split())[:200]
        if not ref:
            return {"ok": False, "error": "project_ref must be a non-empty string."}
        if ref.lower() in {"global", "none", "cross-project", "cross_project"}:
            self.bound_project = None
            self.routing_source = "tool_bind_global"
            self.routing_reason = reason or "Classified as cross-project turn"
            self._service.store.update_zeus_message_project(
                self._user_message_id,
                project_id=None,
                project_slug=None,
            )
            if self._on_project_bound is not None:
                with contextlib.suppress(Exception):
                    self._on_project_bound(None, self.routing_source, self.routing_reason)
            return {"ok": True, "scope": "global", "summary": "Bound turn to global scope."}

        proj = self._service.resolve_project_ref(ref)
        if proj is None:
            return {
                "ok": False,
                "error": f"No registered project matched {ref!r}. Call list_projects first.",
            }
        self._service.store.update_zeus_message_project(
            self._user_message_id,
            project_id=proj.project_id,
            project_slug=proj.slug,
        )
        self.bound_project = proj
        self.routing_source = "tool_bind"
        self.routing_reason = reason or f"Bound to {proj.slug} via bind_project_context"
        if self._on_project_bound is not None:
            with contextlib.suppress(Exception):
                self._on_project_bound(proj, self.routing_source, self.routing_reason)

        prior = [
            m
            for m in self._service.store.list_project_zeus_messages(proj.slug, limit=12)
            if m.message_id != self._user_message_id
        ][-6:]
        summary_md = ""
        try:
            summary_md = self._service.context_store.read_project_context_fresh(
                proj.slug, max_chars=2_000
            ).strip()
        except (GlobalContextError, OSError):
            summary_md = ""
        delegations = self._service.store.list_delegations(project_id=proj.project_id)[-5:]
        return {
            "ok": True,
            "project": {
                "project_id": proj.project_id,
                "slug": proj.slug,
                "name": proj.name,
                "aliases": proj.aliases,
                "root_path": proj.root_path,
            },
            "summary_markdown": summary_md,
            "recent_qa": [
                {
                    "role": m.role,
                    "content": m.content[:400],
                    "created_at": m.created_at.isoformat(),
                }
                for m in prior
            ],
            "recent_delegations": [
                {
                    "delegation_id": d.delegation_id,
                    "status": d.status,
                    "objective": d.objective[:180],
                    "run_ids": d.dispatched_run_ids,
                }
                for d in delegations
            ],
            "summary": f"Bound turn to project '{proj.slug}' ({len(prior)} prior Q&A loaded).",
        }

    def _exec_get_project_status(self, args: dict[str, Any]) -> dict[str, Any]:
        ref = str(args.get("project_ref") or "").strip()
        if not ref:
            return {"ok": False, "error": "project_ref must be a non-empty string."}
        digest = self._service.provisioner.get_project_status(ref)
        return {
            "ok": True,
            "project": digest.project.model_dump(mode="json"),
            "root_exists": digest.root_exists,
            "state_db_exists": digest.state_db_exists,
            "state_db_error": digest.state_db_error,
            "summary_markdown": digest.summary_markdown,
            "counts": digest.counts.model_dump(mode="json"),
            "recent_runs": digest.recent_runs,
            "attention_runs": digest.attention_runs,
            "summary": f"Status for {digest.project.slug}: total={digest.counts.total}",
        }

    def _delegate_to_project_impl(
        self,
        *,
        project: ProjectRecord,
        objective: str,
        constraints: Sequence[str],
        depends_on: Sequence[str],
        mode: str,
        alignment_mode: str = "auto",
    ) -> dict[str, Any]:
        if project.status != "active":
            return {
                "ok": False,
                "error": (
                    f"Project '{project.slug}' is not active (status={project.status}); "
                    "cannot delegate."
                ),
            }
        clean_objective = objective.strip()
        if not clean_objective:
            return {"ok": False, "error": "objective must be a non-empty string."}
        if mode not in ("async", "sync"):
            return {"ok": False, "error": f"Invalid mode {mode!r}; expected 'async' or 'sync'."}
        if alignment_mode not in ("auto", "four_agent", "light"):
            return {
                "ok": False,
                "error": (
                    f"Invalid alignment_mode {alignment_mode!r}; "
                    "expected 'auto', 'four_agent', or 'light'."
                ),
            }

        with self._state_lock:
            pending_esc_id = self._awaiting_user_by_project.get(project.project_id)
        if pending_esc_id is not None:
            pending_pkt = self._service.store.find_escalation(pending_esc_id)
            if pending_pkt is not None and pending_pkt.status == "awaiting_user":
                return {
                    "ok": False,
                    "reason": "awaiting_user_escalation_open",
                    "escalation_id": pending_pkt.escalation_id,
                    "user_card": format_symmetric_user_card(pending_pkt),
                    "user_notice": format_user_escalation_notice(pending_pkt),
                    "next_action": (
                        "STOP delegating to this project. An interactive Escalation Ruling Card "
                        "is already rendered in the UI. Reply in 1-2 concise plain sentences "
                        "pointing the user to choose in the card below; do NOT paste raw "
                        "'[Escalation esc-...]' debug dumps or English placeholders."
                    ),
                    "error": (
                        f"Project '{project.slug}' already has an awaiting_user escalation "
                        f"({pending_pkt.escalation_id}) open in this turn; do not re-delegate."
                    ),
                }

        clean_constraints = [str(item).strip() for item in constraints if str(item).strip()]
        clean_depends_on: list[str] = []
        for dep_raw in depends_on:
            dep_id = str(dep_raw).strip()
            if not dep_id:
                continue
            if self._service.store.find_delegation(dep_id) is None:
                return {
                    "ok": False,
                    "error": f"Unknown depends_on delegation_id: {dep_id!r}.",
                }
            if dep_id not in clean_depends_on:
                clean_depends_on.append(dep_id)

        delegation = DelegationRecord(
            zeus_thread_id=self._thread_id,
            zeus_message_id=self._user_message_id,
            project_id=project.project_id,
            kind="project_hermes",
            objective=clean_objective,
            constraints=clean_constraints,
            depends_on=clean_depends_on,
            status="dispatched",
        )
        self._service.store.create_delegation(delegation)

        forwarded_objective = (
            f"{clean_objective}\n[Alignment Mode: {alignment_mode}]"
            if alignment_mode in ("four_agent", "light")
            else clean_objective
        )
        try:
            with active_delegation_scope(delegation.delegation_id):
                bridge_res = self._service.project_bridge(
                    project,
                    forwarded_objective,
                    clean_constraints,
                    mode,
                )
        except Exception as exc:  # noqa: BLE001 - persist failed delegation truthfully
            failed = self._service.store.update_delegation(
                delegation.delegation_id,
                status="failed",
                summary=f"Bridge error: {exc}",
            )
            with self._state_lock:
                self.delegations.append(failed)
            return {
                "ok": False,
                "error": f"Project Hermes bridge failed for '{project.slug}': {exc}",
                "delegation": failed.model_dump(mode="json"),
            }

        summary = (bridge_res.summary or bridge_res.assistant_reply or "").strip()[:400]
        if bool(bridge_res.ground_truth.get("async_dispatched")):
            current = self._service.store.find_delegation(delegation.delegation_id)
            if current is None or current.status == "dispatched":
                updated = self._service.store.update_delegation(
                    delegation.delegation_id,
                    status=bridge_res.status,
                    target_hermes_thread_id=bridge_res.hermes_thread_id,
                    dispatched_run_ids=bridge_res.dispatched_run_ids,
                    summary=summary,
                )
            else:
                updated = current
        else:
            updated = self._service.store.update_delegation(
                delegation.delegation_id,
                status=bridge_res.status,
                target_hermes_thread_id=bridge_res.hermes_thread_id,
                dispatched_run_ids=bridge_res.dispatched_run_ids,
                summary=summary,
            )
        with self._state_lock:
            self.delegations.append(updated)

        escalation_packet: EscalationPacket | None = None
        if (
            bridge_res.escalation is not None
            or bridge_res.needs_human
            or bridge_res.status == "awaiting_human"
        ):
            raw_draft = (
                dict(bridge_res.escalation) if isinstance(bridge_res.escalation, Mapping) else {}
            )
            if not raw_draft.get("question_summary"):
                raw_draft["question_summary"] = (
                    bridge_res.assistant_reply.strip()
                    or summary
                    or f"Project '{project.slug}' ({updated.delegation_id}) requires ruling."
                )
            raw_draft.setdefault("hermes_thread_id", bridge_res.hermes_thread_id)
            if not raw_draft.get("run_id") and bridge_res.dispatched_run_ids:
                raw_draft["run_id"] = bridge_res.dispatched_run_ids[0]
            escalation_packet = self._service._materialize_escalation_packet(
                delegation=updated,
                zeus_thread_id=self._thread_id,
                draft=raw_draft,
                round_index=0,
            )

        result: dict[str, Any] = {
            "ok": True,
            "delegation": updated.model_dump(mode="json"),
            "project_slug": project.slug,
            "hermes_thread_id": bridge_res.hermes_thread_id,
            "dispatched_run_ids": list(bridge_res.dispatched_run_ids),
            "needs_human": bool(
                escalation_packet is not None and escalation_packet.status == "awaiting_user"
            ),
            "assistant_reply": bridge_res.assistant_reply,
            "ground_truth": dict(bridge_res.ground_truth),
            "handoff_command": _build_handoff_command(
                olympus_home=self._service.olympus_home,
                project_slug=project.slug,
                hermes_thread_id=bridge_res.hermes_thread_id,
            ),
            "summary": summary or f"Delegated to {project.slug} ({updated.delegation_id})",
        }
        if escalation_packet is not None:
            result["escalation"] = self._service._format_fenced_escalation_for_zeus(
                escalation_packet
            )
            if escalation_packet.category == "infra_error":
                result["infra_error"] = True
                result["needs_human"] = False
                result["next_action"] = (
                    "This is a recoverable platform/driver/budget infrastructure failure "
                    "(NOT a business decision). Report the concrete failure plainly without "
                    "A/B/C menus or internal IDs, or retry via delegate_to_project / "
                    "resolve_escalation(action='bounce_hermes')."
                )
            elif escalation_packet.status == "awaiting_user":
                with self._state_lock:
                    self._awaiting_user_by_project[project.project_id] = (
                        escalation_packet.escalation_id
                    )
                result["user_card"] = format_symmetric_user_card(escalation_packet)
                result["user_notice"] = format_user_escalation_notice(escalation_packet)
                result["next_action"] = (
                    "STOP delegating to this project. An interactive Escalation Ruling Card "
                    "is already rendered in the UI. Reply in 1-2 concise plain sentences "
                    "pointing the user to choose in the card below; do NOT paste raw "
                    "'[Escalation esc-...]' debug dumps or English placeholders."
                )
            else:
                result["next_action"] = (
                    f"Call resolve_escalation(escalation_id={escalation_packet.escalation_id!r}, "
                    "action='auto_resolve'|'bounce_hermes'|'escalate_user') before replying."
                )
        return result

    def _exec_create_project(self, args: dict[str, Any]) -> dict[str, Any]:
        name = str(args.get("name") or "").strip()
        if not name:
            return {"ok": False, "error": "name must be a non-empty string."}
        slug_val = args.get("slug")
        slug = str(slug_val).strip() if slug_val is not None and str(slug_val).strip() else None
        parent_val = args.get("parent_dir")
        parent_dir = (
            str(parent_val).strip()
            if parent_val is not None and str(parent_val).strip()
            else None
        )
        init_git = bool(args.get("init_git", True))
        initial_commit = bool(args.get("initial_commit", True))
        scaffold_raw = str(args.get("scaffold") or "minimal").strip()
        if scaffold_raw not in ("minimal", "none"):
            return {
                "ok": False,
                "error": f"Invalid scaffold {scaffold_raw!r}; expected 'minimal' or 'none'.",
            }
        scaffold = cast(ScaffoldKind, scaffold_raw)
        description = str(args.get("description") or "").strip()
        initial_prompt = str(args.get("initial_prompt") or "").strip()
        auto_start_hermes = bool(args.get("auto_start_hermes", True))

        provision = self._service.provisioner.create_project(
            name=name,
            slug=slug,
            parent_dir=parent_dir,
            init_git=init_git,
            initial_commit=initial_commit,
            scaffold=scaffold,
            description=description,
        )
        initial_delegation: dict[str, Any] | None = None
        if initial_prompt and auto_start_hermes:
            initial_delegation = self._delegate_to_project_impl(
                project=provision.project,
                objective=initial_prompt,
                constraints=[],
                depends_on=[],
                mode="async",
            )

        hermes_thread_id = (
            initial_delegation.get("hermes_thread_id")
            if isinstance(initial_delegation, dict)
            else None
        )
        return {
            "ok": True,
            "project": provision.project.model_dump(mode="json"),
            "provision": provision.model_dump(mode="json"),
            "initial_delegation": initial_delegation,
            "handoff_command": _build_handoff_command(
                olympus_home=self._service.olympus_home,
                project_slug=provision.project.slug,
                hermes_thread_id=str(hermes_thread_id) if hermes_thread_id else None,
            ),
            "summary": f"Created project '{provision.project.slug}'",
        }

    def _exec_manage_project(self, args: dict[str, Any]) -> dict[str, Any]:
        action = str(args.get("action") or "").strip()
        if action == "register":
            root_path = str(args.get("root_path") or "").strip()
            if not root_path:
                return {"ok": False, "error": "manage_project(register) requires root_path."}
            name_val = args.get("name")
            name = (
                str(name_val).strip()
                if name_val is not None and str(name_val).strip()
                else None
            )
            slug_val = args.get("slug")
            slug = (
                str(slug_val).strip()
                if slug_val is not None and str(slug_val).strip()
                else None
            )
            description = str(args.get("description") or "").strip()
            result = self._service.provisioner.register_project(
                root_path=root_path,
                name=name,
                slug=slug,
                description=description,
            )
            return {
                "ok": True,
                "action": "register",
                "project": result.project.model_dump(mode="json"),
                "already_registered": result.already_registered,
                "summary": f"Registered project '{result.project.slug}'",
            }
        if action == "rename":
            ref = str(args.get("project_ref") or "").strip()
            if not ref:
                return {"ok": False, "error": "manage_project(rename) requires project_ref."}
            raw_name = args.get("name")
            if not isinstance(raw_name, str) or not raw_name.strip():
                return {"ok": False, "error": "manage_project(rename) requires non-empty name."}
            raw_keep_old_alias = args.get("keep_old_alias", True)
            if not isinstance(raw_keep_old_alias, bool):
                return {
                    "ok": False,
                    "error": "manage_project(rename) keep_old_alias must be a boolean.",
                }
            rename_result = self._service.provisioner.rename_project(
                ref,
                raw_name,
                keep_old_alias=raw_keep_old_alias,
                extra_run_stores=self._service.extra_run_stores,
            )
            return {
                "ok": True,
                "action": "rename",
                "project": rename_result.project.model_dump(mode="json"),
                "previous_name": rename_result.previous_name,
                "changed": rename_result.changed,
                "added_old_name_alias": rename_result.added_old_name_alias,
                "synced_workspace_db": rename_result.synced_workspace_db,
                "workspace_sync_error": rename_result.workspace_sync_error,
                "updated_context_heading": rename_result.updated_context_heading,
                "summary": (
                    f"Renamed project '{rename_result.project.slug}' from "
                    f"{rename_result.previous_name!r} to {rename_result.project.name!r}"
                    if rename_result.changed
                    else (
                        f"Project '{rename_result.project.slug}' is already named "
                        f"{rename_result.project.name!r}"
                    )
                ),
            }
        if action == "archive":
            ref = str(args.get("project_ref") or "").strip()
            if not ref:
                return {"ok": False, "error": "manage_project(archive) requires project_ref."}
            archived = self._service.provisioner.archive_project(ref)
            return {
                "ok": True,
                "action": "archive",
                "project": archived.model_dump(mode="json"),
                "summary": f"Archived project '{archived.slug}'",
            }
        if action == "update_summary":
            ref = str(args.get("project_ref") or "").strip()
            content = str(args.get("content") or "")
            mode_raw = str(args.get("mode") or "replace").strip()
            if not ref:
                return {
                    "ok": False,
                    "error": "manage_project(update_summary) requires project_ref.",
                }
            if not content.strip():
                return {
                    "ok": False,
                    "error": "manage_project(update_summary) requires non-empty content.",
                }
            if mode_raw not in ("replace", "append"):
                return {
                    "ok": False,
                    "error": f"Invalid mode {mode_raw!r}; expected 'replace' or 'append'.",
                }
            mode = cast(ContextWriteMode, mode_raw)
            project = self._service.store.get_project(ref)
            path = self._service.context_store.write_project_context(
                project.slug, content, mode=mode
            )
            return {
                "ok": True,
                "action": "update_summary",
                "project_slug": project.slug,
                "path": str(path),
                "mode": mode,
                "summary": f"Updated summary for '{project.slug}'",
            }
        return {
            "ok": False,
            "error": (
                f"Invalid manage_project action {action!r}; "
                "expected 'register', 'rename', 'archive', or 'update_summary'."
            ),
        }

    def _exec_delegate_to_project(self, args: dict[str, Any]) -> dict[str, Any]:
        ref = str(args.get("project_ref") or "").strip()
        if not ref:
            return {"ok": False, "error": "project_ref must be a non-empty string."}
        objective = str(args.get("objective") or "")
        raw_constraints = args.get("constraints")
        constraints = (
            [str(c) for c in raw_constraints] if isinstance(raw_constraints, list) else []
        )
        raw_depends = args.get("depends_on")
        depends_on = [str(d) for d in raw_depends] if isinstance(raw_depends, list) else []
        mode = str(args.get("mode") or "async").strip()
        alignment_mode = str(args.get("alignment_mode") or "auto").strip()
        project = self._service.store.get_project(ref)
        return self._delegate_to_project_impl(
            project=project,
            objective=objective,
            constraints=constraints,
            depends_on=depends_on,
            mode=mode,
            alignment_mode=alignment_mode,
        )

    def _exec_get_delegation_receipt(self, args: dict[str, Any]) -> dict[str, Any]:
        delegation_id = str(args.get("delegation_id") or "").strip()
        if not delegation_id:
            return {"ok": False, "error": "delegation_id must be a non-empty string."}
        return self._service.refresh_delegation(delegation_id)

    def _exec_update_global_context(self, args: dict[str, Any]) -> dict[str, Any]:
        target = str(args.get("target") or "").strip()
        content = str(args.get("content") or "")
        mode_raw = str(args.get("mode") or "append").strip()
        if target not in ("profile", "handoff", "project", "lesson"):
            return {
                "ok": False,
                "error": (
                    f"Invalid target {target!r}; expected 'profile', 'handoff', "
                    "'project', or 'lesson'."
                ),
            }
        if mode_raw not in ("append", "replace"):
            return {
                "ok": False,
                "error": f"Invalid mode {mode_raw!r}; expected 'append' or 'replace'.",
            }
        mode = cast(ContextWriteMode, mode_raw)

        def _refresh_markdown_fts() -> None:
            """Lightweight Markdown-only nyx_fts.sqlite refresh (never rebuilds transcripts)."""
            with contextlib.suppress(NyxMemoryError, sqlite3.Error, OSError):
                self._service.memory_index.rebuild()

        try:
            if target in ("profile", "handoff"):
                if not content.strip():
                    return {"ok": False, "error": "content must be non-empty."}
                if target == "profile":
                    path = self._service.memory_vault.write_profile(content, mode=mode)
                    stored = self._service.memory_vault.read_profile()
                    _refresh_markdown_fts()
                else:
                    path = self._service.memory_vault.write_handoff(content, mode=mode)
                    stored = self._service.memory_vault.read_handoff()
                return {
                    "ok": True,
                    "target": target,
                    "mode": mode,
                    "path": str(path),
                    "chars": len(stored),
                    "summary": f"Updated global {target} ({mode}, {len(stored)} chars)",
                }

            if target == "project":
                raw_slug = str(args.get("project_slug") or "").strip()
                if not raw_slug:
                    return {
                        "ok": False,
                        "error": "project_slug is required when target='project'.",
                    }
                if not content.strip():
                    return {"ok": False, "error": "content must be non-empty."}
                existing = self._service.store.find_project(raw_slug)
                slug = existing.slug if existing is not None else raw_slug
                path = self._service.memory_vault.write_project(slug, content, mode=mode)
                stored = self._service.memory_vault.read_project(slug)
                _refresh_markdown_fts()
                return {
                    "ok": True,
                    "target": "project",
                    "project_slug": slug,
                    "mode": mode,
                    "path": str(path),
                    "chars": len(stored),
                    "summary": f"Updated project context '{slug}' ({mode}, {len(stored)} chars)",
                }

            # target == "lesson"
            lesson_id_raw = str(args.get("lesson_id") or "").strip() or None
            retire_reason = str(args.get("retire_reason") or "").strip()
            if retire_reason:
                if not lesson_id_raw:
                    return {
                        "ok": False,
                        "error": "lesson_id is required when retiring a lesson.",
                    }
                superseded_by = str(args.get("superseded_by") or "").strip() or None
                retired, path = self._service.memory_vault.retire_lesson(
                    lesson_id_raw,
                    reason=retire_reason,
                    superseded_by=superseded_by,
                )
                _refresh_markdown_fts()
                return {
                    "ok": True,
                    "target": "lesson",
                    "action": "retired",
                    "lesson_id": retired.lesson_id,
                    "citation": retired.citation,
                    "path": str(path),
                    "summary": f"Retired Nyx lesson {retired.lesson_id}",
                }

            existing_lesson = (
                self._service.memory_vault.get_lesson(lesson_id_raw)
                if lesson_id_raw is not None
                else None
            )
            rule = (
                str(args.get("rule") or "").strip()
                or content.strip()
                or (existing_lesson.rule if existing_lesson is not None else "")
            )
            if not rule:
                return {
                    "ok": False,
                    "error": "Provide 'rule' (or 'content') when adding/updating a lesson.",
                }
            title = (
                str(args.get("title") or "").strip()
                or (existing_lesson.title if existing_lesson is not None else "")
                or rule.splitlines()[0][:100]
            )
            trigger = (
                str(args.get("trigger") or "").strip()
                or (existing_lesson.trigger if existing_lesson is not None else "")
                or "When handling matching tasks or rulings"
            )
            has_proj_arg = "project_slug" in args
            raw_proj = str(args.get("project_slug") or "").strip()
            resolved_proj: str | None = None
            if has_proj_arg:
                if raw_proj:
                    existing_proj = self._service.store.find_project(raw_proj)
                    resolved_proj = existing_proj.slug if existing_proj is not None else raw_proj
            elif existing_lesson is not None:
                resolved_proj = existing_lesson.project_slug

            raw_tags = args.get("tags")
            tags = (
                [str(t) for t in raw_tags]
                if isinstance(raw_tags, list)
                else (list(existing_lesson.tags) if existing_lesson is not None else [])
            )
            raw_refs = args.get("grounding_refs")
            refs = [str(r) for r in raw_refs] if isinstance(raw_refs, list) else []
            body = content.strip() if (args.get("rule") and content.strip()) else ""

            record, path = self._service.memory_vault.upsert_lesson(
                title=title,
                trigger=trigger,
                rule=rule,
                lesson_id=lesson_id_raw,
                project_slug=resolved_proj,
                tags=tags,
                source="zeus_hotpath",
                grounding_refs=refs,
                body=body,
            )
            _refresh_markdown_fts()
            return {
                "ok": True,
                "target": "lesson",
                "action": "upserted",
                "lesson_id": record.lesson_id,
                "citation": record.citation,
                "scope": record.scope,
                "project_slug": record.project_slug,
                "path": str(path),
                "summary": f"Recorded Nyx lesson {record.lesson_id} ({record.scope})",
            }
        except (NyxMemoryError, GlobalContextError) as exc:
            return {"ok": False, "error": str(exc)}

    def _exec_recall_memory(self, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query") or "").strip()
        if not query:
            return {"ok": False, "error": "query must be a non-empty string."}

        valid_sources = {"memory", "transcripts"}
        raw_sources = args.get("sources")
        if isinstance(raw_sources, list) and raw_sources:
            parsed_sources = tuple(
                cast(RetrievalSource, str(s).strip().lower())
                for s in raw_sources
                if str(s).strip().lower() in valid_sources
            )
            if not parsed_sources:
                return {
                    "ok": False,
                    "error": "sources must contain 'memory' and/or 'transcripts'.",
                }
        else:
            parsed_sources = ("memory", "transcripts")

        valid_modes = {"fts5", "grep", "vector", "signature", "bm25", "bge_uds"}
        raw_modes = args.get("modes")
        parsed_modes: tuple[RetrievalMode, ...] | None
        if isinstance(raw_modes, list) and raw_modes:
            matched_modes = tuple(
                cast(RetrievalMode, str(m).strip().lower())
                for m in raw_modes
                if str(m).strip().lower() in valid_modes
            )
            if not matched_modes:
                return {
                    "ok": False,
                    "error": (
                        "modes must contain 'fts5', 'grep', 'vector', "
                        "'signature', 'bm25', and/or 'bge_uds'."
                    ),
                }
            parsed_modes = matched_modes
        else:
            parsed_modes = None

        raw_proj = str(args.get("project_slug") or "").strip()
        resolved_proj: str | None = None
        if raw_proj:
            if raw_proj.lower() not in ("*", "all", "global", "none"):
                existing_proj = self._service.store.find_project(raw_proj)
                resolved_proj = existing_proj.slug if existing_proj is not None else raw_proj
        elif self.bound_project is not None:
            resolved_proj = self.bound_project.slug

        regex = bool(args.get("regex", False))
        include_retired = bool(args.get("include_retired", False))
        raw_limit = args.get("limit", 6)
        limit = max(1, min(20, int(raw_limit))) if isinstance(raw_limit, int) else 6

        effective_bound_slug = resolved_proj or (
            self.bound_project.slug if self.bound_project is not None else None
        )
        excluded_archived = _resolve_excluded_archived_slugs(
            self._service.store.list_projects(include_archived=True),
            bound_project_slug=effective_bound_slug,
            query=query,
        )

        try:
            hits = hybrid_search(
                self._service.memory_vault,
                query,
                sources=parsed_sources,
                modes=parsed_modes,
                project_slug=resolved_proj,
                include_global=True,
                include_retired=include_retired,
                regex=regex,
                limit=limit,
                read_only=False,
                excluded_project_slugs=excluded_archived,
                embedder=self._service.embedding_provider,
                index=self._service.memory_index,
            )
        except (NyxMemoryError, sqlite3.Error, OSError) as exc:
            return {"ok": False, "error": str(exc)}

        serialized_hits = [
            {
                "doc_id": h.doc_id,
                "source": h.source,
                "kind": h.kind,
                "citation": h.citation,
                "project_slug": h.project_slug,
                "status": h.status,
                "matched_by": list(h.matched_by),
                "score": h.score,
                "fenced_content": fence_untrusted_data(
                    f"nyx_recall:{h.source}:{h.doc_id}",
                    json.dumps(
                        {"title": h.title, "snippet": h.snippet},
                        ensure_ascii=False,
                    ),
                ),
            }
            for h in hits
        ]
        return {
            "ok": True,
            "query": query,
            "sources": list(parsed_sources),
            "modes": list(parsed_modes if parsed_modes is not None else DEFAULT_HYBRID_MODES),
            "hit_count": len(serialized_hits),
            "hits": serialized_hits,
            "summary": f"Recalled {len(serialized_hits)} hit(s) for {query!r}",
        }

    def _exec_run_general_task(self, args: dict[str, Any]) -> dict[str, Any]:
        prompt = str(args.get("prompt") or "").strip()
        if not prompt:
            return {"ok": False, "error": "prompt must be a non-empty string."}
        title = str(args.get("title") or "").strip() or prompt.splitlines()[0][:80]

        active_projects = self._service.store.list_projects(include_archived=False)
        hijacked = _detect_registered_project_hijack(prompt, active_projects)
        if hijacked is not None:
            return {
                "ok": False,
                "error": (
                    f"Blocked by anti-hijack guard: prompt targets registered project "
                    f"'{hijacked.slug}' ({hijacked.root_path}). "
                    f"Use delegate_to_project(project_ref='{hijacked.slug}', ...) instead of "
                    "run_general_task."
                ),
                "blocked_project_slug": hijacked.slug,
            }

        delegation_id = new_id("del")
        scratch_base = (self._service.olympus_home / "scratch" / delegation_id).resolve()
        workspace_dir = scratch_base / "workspace"
        state_dir = scratch_base / "state"

        delegation = DelegationRecord(
            delegation_id=delegation_id,
            zeus_thread_id=self._thread_id,
            zeus_message_id=self._user_message_id,
            project_id=None,
            kind="general_scratch",
            objective=prompt,
            status="dispatched",
            summary=title,
        )
        self._service.store.create_delegation(delegation)

        try:
            scratch_res = self._service.scratch_runner(
                delegation_id,
                prompt,
                workspace_dir,
                state_dir,
            )
        except Exception as exc:  # noqa: BLE001 - persist failed scratch delegation truthfully
            failed = self._service.store.update_delegation(
                delegation_id,
                status="failed",
                summary=f"Scratch runner error: {exc}",
            )
            self.delegations.append(failed)
            return {
                "ok": False,
                "error": f"Scratch runner failed: {exc}",
                "delegation": failed.model_dump(mode="json"),
            }

        run_ids = [scratch_res.run_id] if scratch_res.run_id else []
        summary = (scratch_res.summary or title).strip()[:400]
        updated = self._service.store.update_delegation(
            delegation_id,
            status=scratch_res.status,
            dispatched_run_ids=run_ids,
            summary=summary,
        )
        self.delegations.append(updated)
        handoff_cmd = _build_handoff_command(
            olympus_home=self._service.olympus_home,
            scratch_run_id=scratch_res.run_id,
            scratch_state_dir=Path(scratch_res.state_dir) if scratch_res.run_id else None,
        )
        return {
            "ok": True,
            "delegation": updated.model_dump(mode="json"),
            "run_id": scratch_res.run_id,
            "workspace_dir": scratch_res.workspace_dir,
            "state_dir": scratch_res.state_dir,
            "handoff_command": handoff_cmd,
            "summary": summary,
        }

    def _exec_resolve_escalation(self, args: dict[str, Any]) -> dict[str, Any]:
        escalation_id = str(args.get("escalation_id") or "").strip()
        if not escalation_id:
            return {"ok": False, "error": "escalation_id must be a non-empty string."}
        action_raw = str(args.get("action") or "").strip()
        if action_raw not in ("auto_resolve", "escalate_user", "bounce_hermes"):
            return {
                "ok": False,
                "error": (
                    f"Invalid action {action_raw!r}; expected "
                    "'auto_resolve', 'escalate_user', or 'bounce_hermes'."
                ),
            }

        raw_refs = args.get("grounding_refs")
        grounding_refs = (
            [str(item).strip() for item in raw_refs if str(item).strip()]
            if isinstance(raw_refs, list)
            else []
        )
        raw_opts = args.get("symmetric_options")
        symmetric_options: list[SymmetricOption] = []
        if isinstance(raw_opts, list):
            for opt in raw_opts:
                if isinstance(opt, Mapping):
                    symmetric_options.append(SymmetricOption.model_validate(dict(opt)))

        ruling_kwargs: dict[str, Any] = {
            "escalation_id": escalation_id,
            "action": action_raw,
            "ruling_message": str(args.get("ruling_message") or "").strip(),
            "question_summary": (
                str(args["question_summary"]).strip()
                if args.get("question_summary") is not None
                and str(args["question_summary"]).strip()
                else None
            ),
            "recommended_option_id": (
                str(args["recommended_option_id"]).strip()
                if args.get("recommended_option_id") is not None
                and str(args["recommended_option_id"]).strip()
                else None
            ),
            "selected_option_id": (
                str(args["selected_option_id"]).strip()
                if args.get("selected_option_id") is not None
                and str(args["selected_option_id"]).strip()
                else None
            ),
            "approve_gate": (
                bool(args["approve_gate"]) if args.get("approve_gate") is not None else None
            ),
            "grounding_refs": grounding_refs,
            "profile_rule_suggestion": (
                str(args["profile_rule_suggestion"]).strip()
                if args.get("profile_rule_suggestion") is not None
                and str(args["profile_rule_suggestion"]).strip()
                else None
            ),
            "symmetric_options": symmetric_options,
        }
        req_id_raw = args.get("ruling_request_id")
        if req_id_raw is not None and str(req_id_raw).strip():
            ruling_kwargs["ruling_request_id"] = str(req_id_raw).strip()

        ruling = EscalationRuling.model_validate(ruling_kwargs)
        res = self._service.apply_zeus_escalation_ruling(
            ruling,
            zeus_thread_id=self._thread_id,
        )
        for key in ("escalation", "next_escalation"):
            esc_obj = res.get(key)
            if (
                isinstance(esc_obj, Mapping)
                and esc_obj.get("status") == "awaiting_user"
                and esc_obj.get("project_id")
                and esc_obj.get("escalation_id")
            ):
                self._awaiting_user_by_project[str(esc_obj["project_id"])] = str(
                    esc_obj["escalation_id"]
                )
        return res

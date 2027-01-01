"""Global Zeus (Chief-of-Staff) service: cross-project router, memory, and scratch lane.

Zeus sits strictly above project-scoped Hermes instances:
- Zero repo-inspection tools (no ``read_file``, ``glob_files``, ``grep_files``)
- Zero direct workflow-dispatch tools (no ``dispatch_run`` or ``list_workflows``)
- Exactly 9 deterministic control-plane tools bridging GlobalStore, GlobalContextStore,
  ProjectProvisioner, Project Hermes instances, mandatory Hermes->Zeus->User escalation
  ruling, and an isolated scratch ``direct_agent`` lane
- Generation-scoped conversation history with atomic ``handoff.md`` hot-reset
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from olympus.core.contracts import (
    DelegationRecord,
    ProjectRecord,
    ZeusAttachment,
    ZeusDigest,
    ZeusDigestTrigger,
    ZeusMessage,
    ZeusThread,
    ZeusTurnResult,
    utc_now,
)
from olympus.core.global_context import (
    GlobalContextError,
    GlobalContextStore,
)
from olympus.core.global_contracts import (
    FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
    contains_forbidden_summary_artifacts,
    format_symmetric_user_card,
    format_user_escalation_notice,
    sanitize_escalation_summary_and_options,
)
from olympus.core.global_store import (
    GlobalStore,
    resolve_olympus_home,
)
from olympus.core.locale import normalize_locale
from olympus.core.store import RunStore
from olympus.harness.driver import (
    ActiveTurnHandle,
    AgentDriver,
    DriverImage,
    format_prompt_with_images,
)
from olympus.memory import (
    EmbeddingProvider,
    NyxIndex,
    NyxVault,
    PreTurnRecallResult,
)
from olympus.memory.contracts import redact_secrets
from olympus.providers.base import LLMProvider
from olympus.providers.types import ChatMessage
from olympus.session.attachments import ZeusAttachmentStore
from olympus.session.hermes import (
    summarize_escalation_with_hermes,
)
from olympus.session.provisioning import (
    ProjectProvisioner,
)
from olympus.session.runner import (
    extract_run_four_agent_progress_readonly,
    extract_run_pause_snapshot_readonly,
)
from olympus.session.zeus_bridges import (
    ProjectHermesBridgeRunner,
    _get_async_bridge_coordinator,
    build_default_project_hermes_bridge,
    build_default_scratch_runner,
)
from olympus.session.zeus_contracts import (
    _CANCELLED_STOP_REASONS,
    _COLD_RECONCILE_REASON,
    ZEUS_TOOL_NAMES,
    AsyncBridgeCompletionCallback,
    EscalationResumeBridge,
    ProjectBoundCallback,
    ProjectHermesBridge,
    ScratchDirectRunner,
    ZeusConfig,
    ZeusEscalationResumeResult,
    ZeusHandoffResult,
    ZeusProjectDelegationResult,
    ZeusScratchResult,
    ZeusTurnCancelledError,
    _build_active_run_progress_summary,
    _build_handoff_command,
    _extract_json_object_safe,
    aggregate_delegation_status,
)
from olympus.session.zeus_contracts import (
    _ZEUS_SYSTEM_PROMPT as _ZEUS_SYSTEM_PROMPT,
)
from olympus.session.zeus_contracts import (
    _build_align_nyx_metadata as _build_align_nyx_metadata,
)
from olympus.session.zeus_contracts import (
    _sanitize_user_facing_ids as _sanitize_user_facing_ids,
)
from olympus.session.zeus_contracts import (
    _sleep_transient_retry as _sleep_transient_retry,
)
from olympus.session.zeus_contracts import (
    match_project_deterministically as match_project_deterministically,
)
from olympus.session.zeus_escalation import _ZeusEscalationMixin
from olympus.session.zeus_escalation_bridge import (
    _build_hermes_handoff_retry_escalation as _build_hermes_handoff_retry_escalation,
)
from olympus.session.zeus_escalation_bridge import (
    _handoff_approved_spec_to_hermes as _handoff_approved_spec_to_hermes,
)
from olympus.session.zeus_escalation_bridge import (
    build_default_escalation_resume_bridge,
)
from olympus.session.zeus_mcp import (
    HostApprovalBroker,
    get_host_approval_broker,
)
from olympus.session.zeus_readonly import (
    _capture_completed_project_delivery_safe,
    _read_hermes_orchestrator_effective_statuses_readonly,
    _read_runs_by_ids_readonly,
    _read_unrecovered_hermes_handoff_failures_readonly,
)
from olympus.session.zeus_readonly import (
    discover_hermes_orchestrator_run_ids_readonly as discover_hermes_orchestrator_run_ids_readonly,
)
from olympus.session.zeus_runtime import (
    _run_zeus_turn_loop as _run_zeus_turn_loop,
)
from olympus.session.zeus_runtime import (
    _ZeusRuntimeMixin,
)
from olympus.session.zeus_toolkit import ZeusToolkit


class ZeusService(_ZeusEscalationMixin, _ZeusRuntimeMixin):
    """Global Chief-of-Staff service coordinating projects, delegations, and global memory."""

    def __init__(
        self,
        *,
        provider: LLMProvider,
        router_provider: LLMProvider | None = None,
        config: ZeusConfig | None = None,
        provisioner: ProjectProvisioner | None = None,
        project_bridge: ProjectHermesBridge | None = None,
        escalation_resume_bridge: EscalationResumeBridge | None = None,
        scratch_runner: ScratchDirectRunner | None = None,
        embedding_provider: EmbeddingProvider | None = None,
        host_driver: AgentDriver | None = None,
        approval_broker: HostApprovalBroker | None = None,
        on_delegation_completion: AsyncBridgeCompletionCallback | None = None,
    ) -> None:
        self.provider = provider
        self.router_provider = router_provider
        self.config = config or ZeusConfig()
        self.extra_run_stores: tuple[RunStore, ...] = tuple(self.config.extra_run_stores)
        self.host_driver = host_driver
        self.approval_broker = approval_broker or get_host_approval_broker()
        self._on_delegation_completion = on_delegation_completion
        if provisioner is not None:
            self.provisioner = provisioner
            self.olympus_home = provisioner.olympus_home
        else:
            self.olympus_home = resolve_olympus_home(self.config.olympus_home)
            self.provisioner = ProjectProvisioner(
                olympus_home=self.olympus_home,
                allowed_roots=self.config.allowed_roots,
            )
        self.context_store = GlobalContextStore(
            self.olympus_home,
            profile_max_chars=self.config.profile_max_chars,
            handoff_max_chars=self.config.handoff_max_chars,
        )
        self.memory_vault = NyxVault(self.olympus_home, context_store=self.context_store)
        self.memory_index = NyxIndex(self.memory_vault)
        self.embedding_provider = embedding_provider
        self.last_preturn_recall: PreTurnRecallResult | None = None
        self.project_bridge: ProjectHermesBridge = (
            project_bridge
            or build_default_project_hermes_bridge(
                provider=self.provider,
                config=self.config,
                store=self.store,
                on_escalation=self._handle_async_bridge_escalation,
                on_completion=self._on_delegation_completion,
            )
        )
        self.escalation_resume_bridge: EscalationResumeBridge = (
            escalation_resume_bridge
            or build_default_escalation_resume_bridge(provider=self.provider, config=self.config)
        )
        self.scratch_runner: ScratchDirectRunner = (
            scratch_runner
            or build_default_scratch_runner(provider=self.provider, config=self.config)
        )

    @property
    def store(self) -> GlobalStore:
        return self.provisioner.store

    def active_async_delegation_ids(self) -> list[str]:
        """Return delegation IDs currently executing on async project Hermes lanes."""
        active: set[str] = set()
        getter = getattr(self.project_bridge, "active_delegation_ids", None)
        if callable(getter):
            active.update(getter())
        coord = _get_async_bridge_coordinator(self.olympus_home)
        if coord is not None:
            active.update(coord.active_delegation_ids())
        return sorted(active)

    def close(self, *, wait: bool = False) -> None:
        """Cleanly shut down background project Hermes execution lanes if owned."""
        shutdown_fn = getattr(self.project_bridge, "shutdown", None)
        if callable(shutdown_fn):
            shutdown_fn(wait=wait)

    def get_or_create_thread(self, thread_id: str | None = None) -> ZeusThread:
        return self.store.get_or_create_zeus_thread(thread_id=thread_id)

    def resolve_project_ref(self, ref: str) -> ProjectRecord | None:
        """Resolve a project by id, slug, canonical path, name, or spoken alias."""
        clean = ref.strip()
        if not clean:
            return None
        direct = self.store.find_project(clean)
        if direct is not None:
            return direct
        wanted = clean.lower()
        for proj in self.store.list_projects(include_archived=False):
            if proj.slug.lower() == wanted or proj.name.lower() == wanted:
                return proj
            if any(alias.lower() == wanted for alias in proj.aliases):
                return proj
        return None

    def send_message(
        self,
        message: str,
        *,
        thread_id: str | None = None,
        attachments: Sequence[ZeusAttachment] = (),
        target_project_slug: str | None = None,
        on_project_bound: ProjectBoundCallback | None = None,
        on_handle: Callable[[ActiveTurnHandle], None] | None = None,
        cancel_event: threading.Event | None = None,
        locale: str | None = None,
    ) -> ZeusTurnResult:
        """Process one conversational turn through Global Zeus and persist receipts."""
        clean_message = message.strip()
        if not clean_message and not attachments:
            raise ValueError("Zeus message must be non-empty")

        thread = (
            self.store.get_zeus_thread(thread_id)
            if thread_id is not None
            else self.store.get_or_create_zeus_thread()
        )
        explicit_locale = normalize_locale(locale)
        if explicit_locale is not None:
            updated_thread = self.store.update_zeus_thread_locale(
                thread.thread_id, explicit_locale
            )
            if updated_thread is not None:
                thread = updated_thread
        claimed_attachments: list[ZeusAttachment] = []
        driver_images: list[DriverImage] = []
        if attachments:
            att_store = ZeusAttachmentStore(self.olympus_home)
            claimed_pairs = att_store.claim_attachments(
                thread.thread_id,
                [(item.attachment_id, item.name) for item in attachments],
            )
            claimed_attachments = [att for att, _ in claimed_pairs]
            driver_images = [
                DriverImage(path=path, mime_type=att.mime_type, name=att.name)
                for att, path in claimed_pairs
            ]
        if self.config.auto_distill_on_gap and self.config.idle_distill_minutes > 0:
            distilled = self.distill_if_idle(
                thread_id=thread.thread_id,
                trigger="gap_auto",
            )
            if distilled is not None:
                thread = self.store.get_zeus_thread(thread.thread_id)

        prior_history = self.store.list_zeus_messages(
            thread.thread_id,
            generation=thread.generation,
        )
        latest_digests = self.store.list_zeus_digests(thread_id=thread.thread_id, limit=1)
        routing_text = clean_message or (
            " ".join(att.name for att in claimed_attachments) if claimed_attachments else ""
        )
        pre_bound = self._resolve_project_pre_turn(
            message=routing_text,
            target_project_slug=target_project_slug,
            recent_history=prior_history,
            latest_digest=latest_digests[0] if latest_digests else None,
        )
        initial_project = pre_bound[0] if pre_bound is not None else None
        initial_source = pre_bound[1] if pre_bound is not None else None
        initial_reason = pre_bound[2] if pre_bound is not None else None

        user_msg = self.store.append_zeus_message(
            thread_id=thread.thread_id,
            role="user",
            content=clean_message,
            attachments=claimed_attachments,
            generation=thread.generation,
            project_id=initial_project.project_id if initial_project is not None else None,
            project_slug=initial_project.slug if initial_project is not None else None,
        )
        if initial_project is not None and on_project_bound is not None:
            with contextlib.suppress(Exception):
                on_project_bound(
                    initial_project,
                    initial_source or "router",
                    initial_reason or "",
                )

        pre_turn_escalation_ids = {
            e.escalation_id for e in self.store.list_escalations(zeus_thread_id=thread.thread_id)
        }
        toolkit = ZeusToolkit(
            service=self,
            thread_id=thread.thread_id,
            user_message_id=user_msg.message_id,
            on_project_bound=on_project_bound,
            initial_project=initial_project,
            initial_routing_source=initial_source,
            initial_routing_reason=initial_reason,
        )
        prompt_user_text = format_prompt_with_images(
            clean_message or ("Please inspect the attached image(s)." if driver_images else ""),
            driver_images,
        )
        initial_messages = self._build_turn_messages(
            thread=thread,
            history=prior_history,
            user_message=prompt_user_text,
            resolved_project=initial_project,
            locale=explicit_locale,
        )
        resolved_host = self._resolve_host_driver()
        if resolved_host is not None:
            host_driver, host_driver_opts = resolved_host
            preturn_recall_xml = (
                self.last_preturn_recall.rendered_xml
                if self.last_preturn_recall is not None
                else ""
            )
            outcome = self._run_zeus_driver_turn(
                driver=host_driver,
                driver_opts=host_driver_opts,
                toolkit=toolkit,
                thread=thread,
                user_message_id=user_msg.message_id,
                initial_messages=initial_messages,
                clean_message=clean_message,
                incremental_user_prompt=prompt_user_text,
                preturn_recall_xml=preturn_recall_xml,
                images=driver_images,
                initial_project=initial_project,
                on_handle=on_handle,
                cancel_event=cancel_event,
            )
        else:
            outcome = _run_zeus_turn_loop(
                provider=self.provider,
                toolkit=toolkit,
                initial_messages=initial_messages,
                max_steps=self.config.max_steps,
                temperature=self.config.temperature,
                on_handle=on_handle,
                cancel_event=cancel_event,
            )
        is_cancelled = outcome.stop_reason in _CANCELLED_STOP_REASONS or (
            cancel_event is not None and cancel_event.is_set()
        )
        raw_reply_text = outcome.final_content.strip()
        reply_text = raw_reply_text
        if not reply_text and not is_cancelled:
            if toolkit.delegations:
                latest = toolkit.delegations[-1]
                reply_text = (
                    f"Recorded delegation {latest.delegation_id} ({latest.kind}, {latest.status})."
                )
            elif outcome.stop_reason.startswith("stalled:"):
                reply_text = (
                    f"Zeus paused due to progress stall ({outcome.stop_reason}) without a summary."
                )
            elif outcome.stop_reason == "safety_circuit_breaker":
                reply_text = "Zeus reached the safety circuit-breaker ceiling without a summary."
            else:
                reply_text = f"Zeus stopped ({outcome.stop_reason}) without a response."
        elif not reply_text and is_cancelled and toolkit.delegations:
            latest = toolkit.delegations[-1]
            reply_text = (
                f"Recorded delegation {latest.delegation_id} ({latest.kind}, {latest.status})."
            )

        # End-of-turn deterministic backfill: if project attribution was not yet bound (and not
        # explicitly marked global by bind_project_context) and all delegations point to one
        # registered project, stamp both user and assistant messages.
        final_project = toolkit.bound_project
        final_source = toolkit.routing_source
        final_reason = toolkit.routing_reason
        if (
            final_project is None
            and final_source != "tool_bind_global"
            and toolkit.delegations
        ):
            del_project_ids = {d.project_id for d in toolkit.delegations if d.project_id}
            if len(del_project_ids) == 1:
                only_pid = next(iter(del_project_ids))
                inferred = self.store.find_project(only_pid)
                if inferred is not None:
                    final_project = inferred
                    final_source = "delegation_backfill"
                    final_reason = f"Inferred from delegation to '{inferred.slug}'"
                    user_msg = self.store.update_zeus_message_project(
                        user_msg.message_id,
                        project_id=inferred.project_id,
                        project_slug=inferred.slug,
                    )
                    if on_project_bound is not None:
                        with contextlib.suppress(Exception):
                            on_project_bound(inferred, final_source, final_reason)
        elif final_project is not None and user_msg.project_id != final_project.project_id:
            user_msg = self.store.update_zeus_message_project(
                user_msg.message_id,
                project_id=final_project.project_id,
                project_slug=final_project.slug,
            )
        elif final_project is None and (
            user_msg.project_id is not None or user_msg.project_slug is not None
        ):
            user_msg = user_msg.model_copy(update={"project_id": None, "project_slug": None})

        reply_text = _sanitize_user_facing_ids(reply_text)

        # Fail-closed orphan guard: if Zeus exited its turn leaving a turn-created escalation
        # unresolved in open/zeus_internal, atomically promote it to user_inbox so it never gets
        # silently orphaned when the LLM writes prose without calling resolve_escalation.
        post_turn_escalations = self.store.list_escalations(zeus_thread_id=thread.thread_id)
        cards_to_append: list[str] = []
        for pkt in post_turn_escalations:
            if pkt.escalation_id in pre_turn_escalation_ids:
                continue
            if pkt.category == "infra_error":
                continue
            if pkt.status == "open" and pkt.scope == "zeus_internal":
                promote_kwargs: dict[str, Any] = {}
                needs_orphan_sanitize = (
                    (
                        (pkt.pause_kind == "blocked" or bool(pkt.raw_error))
                        and (
                            contains_forbidden_summary_artifacts(pkt.question_summary)
                            or len(pkt.options) < 2
                        )
                    )
                    or contains_forbidden_summary_artifacts(pkt.question_summary)
                )
                if needs_orphan_sanitize:
                    fallback_sanitized = sanitize_escalation_summary_and_options(
                        candidate_summary=pkt.question_summary,
                        candidate_options=pkt.options,
                        candidate_recommended_option_id=pkt.recommended_option_id,
                        deterministic_raw_error=pkt.raw_error,
                        pause_kind=pkt.pause_kind,
                        gate=pkt.gate,
                        run_id=pkt.run_id,
                        allow_raw_error_from_summary=True,
                    )
                    promote_kwargs = {
                        "question_summary": fallback_sanitized.question_summary,
                        "raw_error": fallback_sanitized.raw_error,
                        "options": fallback_sanitized.options,
                        "recommended_option_id": fallback_sanitized.recommended_option_id,
                    }
                promoted = self.store.promote_open_escalation_to_user_inbox(
                    pkt.escalation_id,
                    ruling_payload={
                        "enforced_action": "escalate_user",
                        "reason": "turn_ended_without_ruling",
                    },
                    **promote_kwargs,
                )
                if (
                    promoted is not None
                    and f"[Escalation {promoted.escalation_id}]" not in reply_text
                    and promoted.question_summary not in reply_text
                ):
                    cards_to_append.append(format_user_escalation_notice(promoted))
            elif (
                pkt.pause_kind == "verification_stop_loss"
                and pkt.status == "awaiting_user"
                and pkt.scope == "user_inbox"
                and not raw_reply_text
            ):
                cards_to_append.append(format_user_escalation_notice(pkt))
        if cards_to_append:
            cards_block = "\n\n".join(cards_to_append)
            reply_text = f"{reply_text}\n\n{cards_block}" if reply_text else cards_block

        if is_cancelled and not reply_text.strip() and not toolkit.delegations:
            raise ZeusTurnCancelledError(
                stop_reason="cancelled",
                user_message=user_msg,
                resolved_project_id=final_project.project_id if final_project is not None else None,
                resolved_project_slug=final_project.slug if final_project is not None else None,
                routing_source=final_source,
                routing_reason=final_reason,
            )

        usage = {
            "input_tokens": outcome.total_input_tokens,
            "output_tokens": outcome.total_output_tokens,
        }
        assistant_msg = self.store.append_zeus_message(
            thread_id=thread.thread_id,
            role="assistant",
            content=reply_text,
            delegations=toolkit.delegations,
            tool_trace=toolkit.tool_trace,
            token_usage=usage,
            generation=thread.generation,
            project_id=final_project.project_id if final_project is not None else None,
            project_slug=final_project.slug if final_project is not None else None,
        )
        updated_thread = self.store.get_zeus_thread(thread.thread_id)
        return ZeusTurnResult(
            thread=updated_thread,
            user_message=user_msg,
            assistant_message=assistant_msg,
            delegations=list(toolkit.delegations),
            resolved_project_id=final_project.project_id if final_project is not None else None,
            resolved_project_slug=final_project.slug if final_project is not None else None,
            routing_source=final_source,
            routing_reason=final_reason,
            steps_taken=outcome.steps_taken,
            stop_reason=outcome.stop_reason,
            input_tokens=outcome.total_input_tokens,
            output_tokens=outcome.total_output_tokens,
        )

    def refresh_delegation(
        self,
        delegation_id: str,
        *,
        allow_llm_summary: bool = True,
    ) -> dict[str, Any]:
        """Pull live read-only run statuses for a delegation and update GlobalStore."""
        delegation = self.store.get_delegation(delegation_id)
        project: ProjectRecord | None = None
        state_dir: Path | None = None
        handoff_command = _build_handoff_command(olympus_home=self.olympus_home)

        if delegation.kind == "project_hermes" and delegation.project_id:
            project = self.store.find_project(delegation.project_id)
            if project is not None:
                state_dir = Path(project.state_dir).expanduser().resolve()
                handoff_command = _build_handoff_command(
                    olympus_home=self.olympus_home,
                    project_slug=project.slug,
                    hermes_thread_id=delegation.target_hermes_thread_id,
                )
        elif delegation.kind == "general_scratch":
            state_dir = (
                self.olympus_home / "scratch" / delegation.delegation_id / "state"
            ).resolve()
            if delegation.dispatched_run_ids:
                handoff_command = _build_handoff_command(
                    olympus_home=self.olympus_home,
                    scratch_run_id=delegation.dispatched_run_ids[0],
                    scratch_state_dir=state_dir,
                )

        runs: list[dict[str, Any]] = []
        state_db_error: str | None = None
        active_for_discovery = delegation.status in {
            "queued",
            "pending",
            "dispatched",
            "running",
            "awaiting_human",
            "paused",
        }
        if (
            state_dir is not None
            and delegation.target_hermes_thread_id
            and active_for_discovery
        ):
            discovered_orch = discover_hermes_orchestrator_run_ids_readonly(
                state_dir / "olympus.db",
                delegation.target_hermes_thread_id,
                since_iso=delegation.created_at.isoformat(),
            )
            if discovered_orch:
                merged_run_ids = list(
                    dict.fromkeys([*delegation.dispatched_run_ids, *discovered_orch])
                )
                if merged_run_ids != list(delegation.dispatched_run_ids):
                    if not self.store.read_only:
                        delegation = self.store.update_delegation(
                            delegation.delegation_id,
                            dispatched_run_ids=merged_run_ids,
                        )
                    else:
                        delegation = delegation.model_copy(
                            update={"dispatched_run_ids": merged_run_ids}
                        )

        if delegation.dispatched_run_ids and state_dir is not None:
            db_path = state_dir / "olympus.db"
            runs, raw_statuses, state_db_error = _read_runs_by_ids_readonly(
                db_path,
                delegation.dispatched_run_ids,
            )
            effective_statuses: list[str] = list(raw_statuses)
            if state_db_error is None:
                unrecovered_handoff_failures = (
                    _read_unrecovered_hermes_handoff_failures_readonly(
                        db_path,
                        delegation.dispatched_run_ids,
                    )
                )
                open_retry_run_ids: set[str] = set()
                if unrecovered_handoff_failures:
                    open_escs_for_check = self.store.list_escalations(
                        delegation_id=delegation.delegation_id,
                        status=("open", "awaiting_user"),
                    )
                    open_retry_run_ids = {
                        esc.run_id
                        for esc in open_escs_for_check
                        if esc.run_id and esc.run_id in unrecovered_handoff_failures
                    }
                orch_run_ids = [
                    str(run_entry.get("run_id") or "")
                    for run_entry in runs
                    if run_entry.get("workflow_name") == "hermes_orchestrator"
                    and run_entry.get("run_id")
                ]
                orch_effective_map = (
                    _read_hermes_orchestrator_effective_statuses_readonly(db_path, orch_run_ids)
                    if orch_run_ids
                    else {}
                )
                effective_statuses = []
                for run_entry in runs:
                    run_id_str = str(run_entry.get("run_id") or "")
                    run_status_str = str(run_entry.get("status") or "").lower()
                    if run_id_str and run_id_str in unrecovered_handoff_failures:
                        effective_status = (
                            "awaiting_human"
                            if run_id_str in open_retry_run_ids
                            else "failed"
                        )
                        run_entry["handoff_status"] = "failed"
                        run_entry["effective_status"] = effective_status
                        effective_statuses.append(effective_status)
                    elif run_id_str in orch_effective_map and run_status_str in (
                        "running",
                        "created",
                        "queued",
                    ):
                        orch_eff = orch_effective_map[run_id_str]
                        if orch_eff != run_status_str:
                            run_entry["effective_status"] = orch_eff
                        effective_statuses.append(orch_eff)
                    elif run_status_str and run_status_str != "missing":
                        effective_statuses.append(run_status_str)
                    if not run_id_str or run_status_str in (
                        "missing",
                        "completed",
                        "cancelled",
                        "failed",
                    ):
                        continue
                    progress = extract_run_four_agent_progress_readonly(db_path, run_id_str)
                    if progress is not None:
                        run_entry["four_agent_progress"] = progress
            if state_db_error is None and effective_statuses:
                new_status = aggregate_delegation_status(
                    effective_statuses,
                    fallback=delegation.status,
                )
                if new_status == "completed" and (
                    delegation.delegation_id in self.active_async_delegation_ids()
                ):
                    new_status = "running"
                elif delegation.status in {"completed", "failed", "cancelled"} and (
                    new_status == "running"
                ):
                    new_status = delegation.status
                elif delegation.status == "awaiting_human" and new_status != "awaiting_human":
                    non_orch_completed_rids = {
                        str(r.get("run_id") or "")
                        for r in runs
                        if str(r.get("status") or "").lower() == "completed"
                        and r.get("workflow_name") != "hermes_orchestrator"
                    }
                    still_open_escs = [
                        esc
                        for esc in self.store.list_escalations(
                            delegation_id=delegation.delegation_id,
                            status=("open", "awaiting_user"),
                        )
                        if not (
                            esc.run_id
                            and esc.run_id in non_orch_completed_rids
                            and esc.category != "failed"
                        )
                    ]
                    if still_open_escs:
                        new_status = "awaiting_human"
                live_summary = (
                    _build_active_run_progress_summary(runs)
                    if new_status == "running"
                    else None
                )
                should_update_summary = (
                    live_summary is not None and live_summary != delegation.summary
                )
                if new_status != delegation.status or should_update_summary:
                    if not self.store.read_only:
                        delegation = self.store.update_delegation(
                            delegation.delegation_id,
                            status=new_status,
                            summary=live_summary if should_update_summary else None,
                        )
                    else:
                        updates: dict[str, Any] = {"status": new_status}
                        if should_update_summary and live_summary is not None:
                            updates["summary"] = live_summary
                        delegation = delegation.model_copy(update=updates)

            if (
                not self.store.read_only
                and state_db_error is None
                and delegation.kind == "project_hermes"
                and delegation.project_id is not None
            ):
                completed_run_ids = {
                    str(run_entry.get("run_id") or "")
                    for run_entry in runs
                    if str(run_entry.get("status") or "").lower() == "completed"
                }
                existing_tracked = [
                    esc
                    for esc in self.store.list_escalations(
                        delegation_id=delegation.delegation_id,
                    )
                    if esc.status != "superseded"
                ]
                for esc in existing_tracked:
                    if (
                        esc.run_id
                        and esc.run_id in completed_run_ids
                        and esc.status in ("open", "awaiting_user")
                        and esc.pause_kind == FOUR_AGENT_SPEC_RULING_PAUSE_KIND
                        and esc.category != "failed"
                    ):
                        self.store.mark_escalation_applied(
                            esc.escalation_id,
                            status="superseded",
                            ruling_payload_patch={"superseded_reason": "run_completed"},
                        )
                cold_reconciled_run_ids = {
                    str(run_entry.get("run_id") or "")
                    for run_entry in runs
                    if str(run_entry.get("reconcile_reason") or "").strip()
                    == _COLD_RECONCILE_REASON
                }
                tracked_keys = {(esc.run_id, esc.artifact_hash) for esc in existing_tracked}
                max_tracked_round = max(
                    (esc.round_index for esc in existing_tracked),
                    default=-1,
                )
                for run_id in delegation.dispatched_run_ids:
                    if run_id in cold_reconciled_run_ids:
                        continue
                    snap = extract_run_pause_snapshot_readonly(db_path, run_id)
                    if snap is None:
                        continue
                    key = (run_id, str(snap.get("artifact_hash") or ""))
                    if key not in tracked_keys:
                        snap["hermes_thread_id"] = delegation.target_hermes_thread_id
                        enriched_snap = summarize_escalation_with_hermes(
                            provider=self.provider if allow_llm_summary else None,
                            snapshot=snap,
                        )
                        preview_obj = enriched_snap.get("spec_preview")
                        preview_round = (
                            int(preview_obj["round_index"])
                            if isinstance(preview_obj, Mapping)
                            and isinstance(preview_obj.get("round_index"), int)
                            else 0
                        )
                        next_esc_round = max(preview_round, max_tracked_round + 1, 0)
                        self._materialize_escalation_packet(
                            delegation=delegation,
                            zeus_thread_id=delegation.zeus_thread_id,
                            draft=enriched_snap,
                            round_index=next_esc_round,
                        )
                        max_tracked_round = max(max_tracked_round, next_esc_round)
                        tracked_keys.add(key)

        open_escalations = self.store.list_escalations(
            delegation_id=delegation.delegation_id,
            status=("open", "awaiting_user"),
        )
        if (
            not self.store.read_only
            and project is not None
            and delegation.status == "completed"
            and delegation.dispatched_run_ids
        ):
            _capture_completed_project_delivery_safe(
                olympus_home=self.olympus_home,
                project=project,
                run_ids=delegation.dispatched_run_ids,
                objective=delegation.objective,
            )
        return {
            "ok": True,
            "delegation": delegation.model_dump(mode="json"),
            "project_slug": project.slug if project is not None else None,
            "status": delegation.status,
            "runs": runs,
            "escalations": [
                self._format_fenced_escalation_for_zeus(esc) for esc in open_escalations
            ],
            "user_cards": [
                format_symmetric_user_card(esc)
                for esc in open_escalations
                if esc.status == "awaiting_user"
            ],
            "state_db_error": state_db_error,
            "handoff_command": handoff_command,
            "summary": (
                f"Delegation {delegation.delegation_id}: status={delegation.status}"
                + (f" (open_escalations={len(open_escalations)})" if open_escalations else "")
                + (f" (db_error={state_db_error})" if state_db_error else "")
            ),
        }

    def _build_deterministic_handoff_summary(
        self,
        *,
        thread: ZeusThread,
        messages: Sequence[ZeusMessage],
        delegations: Sequence[DelegationRecord],
    ) -> str:
        lines: list[str] = [
            f"# Zeus Handoff (thread={thread.thread_id}, from_gen={thread.generation})",
            "",
        ]
        active_dels = [
            d
            for d in delegations
            if d.status in ("dispatched", "running", "awaiting_human", "paused")
        ]
        recent_dels = active_dels or list(delegations[-5:])
        if recent_dels:
            lines.append("## Delegations")
            for d in recent_dels[-10:]:
                obj = " ".join(d.objective.split())[:100]
                lines.append(f"- {d.delegation_id} [{d.kind}:{d.status}] {obj}")
            lines.append("")

        if messages:
            lines.append("## Recent Conversation Highlights")
            for msg in messages[-8:]:
                snippet = " ".join(msg.content.split())[:120]
                lines.append(f"- [{msg.role}] {snippet}")
            lines.append("")
        else:
            lines.append("No messages recorded in previous generation.")

        digest = "\n".join(lines).strip()
        if len(digest) > self.config.handoff_max_chars:
            digest = digest[: self.config.handoff_max_chars].rstrip()
        return digest

    def _build_structured_deterministic_digest(
        self,
        *,
        thread: ZeusThread,
        messages: Sequence[ZeusMessage],
        delegations: Sequence[DelegationRecord],
    ) -> tuple[str, list[str], dict[str, list[str]], list[str]]:
        """Deterministic fallback digest grouping key highlights by project & open loops."""
        decisions: list[str] = []
        project_highlights: dict[str, list[str]] = {}
        open_loops: list[str] = []

        for d in delegations[-8:]:
            obj = redact_secrets(" ".join(d.objective.split())[:120])
            if d.status in {"dispatched", "running", "awaiting_human", "paused"}:
                open_loops.append(f"[{d.status}] {obj}")
            elif d.status == "completed":
                decisions.append(f"Completed: {obj}")

        for msg in messages[-12:]:
            snippet = redact_secrets(" ".join(msg.content.split())[:140])
            if not snippet:
                continue
            if msg.project_slug:
                bucket = project_highlights.setdefault(msg.project_slug, [])
                if len(bucket) < 3:
                    prefix = "Q" if msg.role == "user" else "A"
                    bucket.append(f"{prefix}: {snippet}")
            elif msg.role == "assistant" and len(decisions) < 4:
                decisions.append(snippet)

        md_lines = [
            f"# Zeus Episode Digest — {redact_secrets(thread.title)} (gen#{thread.generation})",
            "",
        ]
        if decisions:
            md_lines.append("## Decisions & Outcomes")
            md_lines.extend(f"- {item}" for item in decisions[:5])
            md_lines.append("")
        if project_highlights:
            md_lines.append("## Project Highlights")
            for slug, items in project_highlights.items():
                md_lines.append(f"- **{slug}**: " + " / ".join(items[:2]))
            md_lines.append("")
        if open_loops:
            md_lines.append("## Open Loops")
            md_lines.extend(f"- {item}" for item in open_loops[:5])
            md_lines.append("")
        if len(md_lines) <= 2:
            md_lines.append(
                redact_secrets(
                    self._build_deterministic_handoff_summary(
                        thread=thread,
                        messages=messages,
                        delegations=delegations,
                    )
                )
            )
        summary_md = "\n".join(md_lines).strip()
        if len(summary_md) > self.config.handoff_max_chars:
            summary_md = summary_md[: self.config.handoff_max_chars].rstrip()
        return summary_md, decisions[:6], project_highlights, open_loops[:6]

    def _distill_with_llm(
        self,
        *,
        thread: ZeusThread,
        messages: Sequence[ZeusMessage],
        delegations: Sequence[DelegationRecord],
    ) -> tuple[str, list[str], dict[str, list[str]], list[str]] | None:
        """Semantically distill one conversation episode using router_provider or main provider."""
        distiller = self.router_provider or self.provider
        transcript_lines = []
        for msg in messages[-16:]:
            tag = f"#{msg.project_slug}" if msg.project_slug else "global"
            clean = redact_secrets(" ".join(msg.content.split())[:320])
            transcript_lines.append(f"[{msg.role} | {tag}] {clean}")
        del_lines = [
            f"- {d.delegation_id} [{d.status}] {redact_secrets(d.objective[:140])}"
            for d in delegations[-8:]
        ]
        system_prompt = (
            "Distill this completed conversation episode into concise, high-signal keypoints to "
            "inject into the next conversation turn. Preserve project names, metrics, decisions, "
            "and unfinished open loops. Never include secrets or tokens. Respond ONLY with JSON: "
            '{"decisions": [str], "project_highlights": {"<slug>": [str]}, '
            '"open_loops": [str], "summary_markdown": "<compact markdown <= 900 chars>"}.'
        )
        user_prompt = (
            f"Thread: {redact_secrets(thread.title)} (gen#{thread.generation})\n\n"
            "Conversation:\n"
            + "\n".join(transcript_lines)
            + ("\n\nDelegations:\n" + "\n".join(del_lines) if del_lines else "")
        )
        try:
            response = distiller.complete(
                messages=[
                    ChatMessage(role="system", content=system_prompt),
                    ChatMessage(role="user", content=user_prompt),
                ],
                temperature=0.0,
            )
        except Exception:  # noqa: BLE001 - fall back to deterministic distillation
            return None

        parsed = _extract_json_object_safe(str(getattr(response, "content", "") or ""))
        if not parsed:
            return None
        raw_decisions = parsed.get("decisions")
        raw_highlights = parsed.get("project_highlights")
        raw_loops = parsed.get("open_loops")
        raw_md = str(parsed.get("summary_markdown") or "").strip()

        decisions = (
            [redact_secrets(str(x).strip()) for x in raw_decisions if str(x).strip()][:8]
            if isinstance(raw_decisions, list)
            else []
        )
        open_loops = (
            [redact_secrets(str(x).strip()) for x in raw_loops if str(x).strip()][:8]
            if isinstance(raw_loops, list)
            else []
        )
        project_highlights: dict[str, list[str]] = {}
        if isinstance(raw_highlights, dict):
            for slug, items in raw_highlights.items():
                if isinstance(items, list):
                    cleaned = [redact_secrets(str(x).strip()) for x in items if str(x).strip()][:5]
                    if cleaned:
                        project_highlights[str(slug).strip()] = cleaned

        if not raw_md:
            parts: list[str] = []
            if decisions:
                parts.append("## Decisions\n" + "\n".join(f"- {d}" for d in decisions))
            if project_highlights:
                lines = [f"- **{s}**: " + "; ".join(v) for s, v in project_highlights.items()]
                parts.append("## Project Highlights\n" + "\n".join(lines))
            if open_loops:
                parts.append("## Open Loops\n" + "\n".join(f"- {x}" for x in open_loops))
            raw_md = "\n\n".join(parts).strip()
        if not raw_md:
            return None
        summary_md = redact_secrets(raw_md)[: self.config.handoff_max_chars].rstrip()
        return summary_md, decisions, project_highlights, open_loops

    def distill_generation(
        self,
        *,
        thread_id: str | None = None,
        trigger: ZeusDigestTrigger = "manual_handoff",
        use_llm: bool = True,
    ) -> ZeusDigest | None:
        """Distill current generation keypoints, persist handoff.md + ZeusDigest, advance gen."""
        thread = (
            self.store.get_zeus_thread(thread_id)
            if thread_id is not None
            else self.store.get_or_create_zeus_thread()
        )
        gen = thread.generation
        gen_messages = self.store.list_zeus_messages(thread.thread_id, generation=gen)
        if not gen_messages:
            return None

        msg_ids = {m.message_id for m in gen_messages}
        thread_delegations = [
            d
            for d in self.store.list_delegations(zeus_thread_id=thread.thread_id)
            if d.zeus_message_id is None or d.zeus_message_id in msg_ids
        ]

        distilled: tuple[str, list[str], dict[str, list[str]], list[str]] | None = None
        if use_llm and not self.config.record_only:
            distilled = self._distill_with_llm(
                thread=thread,
                messages=gen_messages,
                delegations=thread_delegations,
            )
        if distilled is None:
            distilled = self._build_structured_deterministic_digest(
                thread=thread,
                messages=gen_messages,
                delegations=thread_delegations,
            )

        summary_md, decisions, project_highlights, open_loops = distilled
        expected_max_seq = gen_messages[-1].seq
        digest = self.store.commit_zeus_digest_and_advance_generation(
            thread_id=thread.thread_id,
            expected_generation=gen,
            expected_max_seq=expected_max_seq,
            trigger=trigger,
            summary_markdown=summary_md,
            decisions=decisions,
            project_highlights=project_highlights,
            open_loops=open_loops,
            message_count=len(gen_messages),
            first_message_at=gen_messages[0].created_at,
            last_message_at=gen_messages[-1].created_at,
        )
        if digest is None:
            return None
        with contextlib.suppress(GlobalContextError, OSError):
            self.context_store.write_handoff(summary_md, mode="replace")
        return digest

    def distill_if_idle(
        self,
        *,
        thread_id: str | None = None,
        idle_minutes: int | None = None,
        trigger: ZeusDigestTrigger = "idle_auto",
        now: datetime | None = None,
        use_llm: bool = True,
    ) -> ZeusDigest | None:
        """Auto-distill and advance generation when a thread has been idle past the threshold."""
        threshold = (
            self.config.idle_distill_minutes if idle_minutes is None else int(idle_minutes)
        )
        if threshold <= 0:
            return None
        thread = (
            self.store.find_zeus_thread(thread_id)
            if thread_id is not None
            else self.store.get_or_create_zeus_thread()
        )
        if thread is None:
            return None
        latest_msg = self.store.get_latest_zeus_message(
            thread.thread_id, generation=thread.generation
        )
        if latest_msg is None:
            return None
        if self.store.find_zeus_digest(thread.thread_id, thread.generation) is not None:
            return None
        current_time = now or utc_now()
        elapsed = current_time - latest_msg.created_at
        if elapsed < timedelta(minutes=threshold):
            return None
        return self.distill_generation(
            thread_id=thread.thread_id,
            trigger=trigger,
            use_llm=use_llm,
        )

    def handoff(
        self,
        *,
        thread_id: str | None = None,
        summary: str | None = None,
    ) -> ZeusHandoffResult:
        """Atomically write handoff.md and increment thread generation for a clean hot-reset."""
        thread = (
            self.store.get_zeus_thread(thread_id)
            if thread_id is not None
            else self.store.get_or_create_zeus_thread()
        )
        previous_generation = thread.generation
        gen_messages = self.store.list_zeus_messages(
            thread.thread_id,
            generation=previous_generation,
        )
        thread_delegations = self.store.list_delegations(zeus_thread_id=thread.thread_id)
        decisions: list[str] = []
        project_highlights: dict[str, list[str]] = {}
        open_loops: list[str] = []
        if summary is not None and summary.strip():
            handoff_text = summary.strip()
        else:
            handoff_text, decisions, project_highlights, open_loops = (
                self._build_structured_deterministic_digest(
                    thread=thread,
                    messages=gen_messages,
                    delegations=thread_delegations,
                )
            )

        handoff_path = self.context_store.write_handoff(handoff_text, mode="replace")
        if gen_messages or summary is not None:
            self.store.record_zeus_digest(
                thread_id=thread.thread_id,
                generation=previous_generation,
                trigger="manual_handoff",
                summary_markdown=redact_secrets(handoff_text),
                decisions=decisions,
                project_highlights=project_highlights,
                open_loops=open_loops,
                message_count=len(gen_messages),
                first_message_at=gen_messages[0].created_at if gen_messages else None,
                last_message_at=gen_messages[-1].created_at if gen_messages else None,
            )
        updated_thread = self.store.increment_zeus_generation(thread.thread_id)
        return ZeusHandoffResult(
            thread=updated_thread,
            handoff_path=str(handoff_path),
            previous_generation=previous_generation,
            new_generation=updated_thread.generation,
            summary=handoff_text,
        )

    def reset(self, *, thread_id: str | None = None) -> ZeusThread:
        """Increment thread generation without overwriting handoff.md (preserves full history)."""
        thread = (
            self.store.get_zeus_thread(thread_id)
            if thread_id is not None
            else self.store.get_or_create_zeus_thread()
        )
        return self.store.increment_zeus_generation(thread.thread_id)


__all__ = [
    "ZEUS_TOOL_NAMES",
    "EscalationResumeBridge",
    "ProjectHermesBridge",
    "ScratchDirectRunner",
    "ZeusConfig",
    "ZeusEscalationResumeResult",
    "ZeusHandoffResult",
    "ProjectHermesBridgeRunner",
    "ZeusProjectDelegationResult",
    "ZeusScratchResult",
    "ZeusService",
    "ZeusToolkit",
    "ZeusTurnCancelledError",
    "aggregate_delegation_status",
    "build_default_escalation_resume_bridge",
    "build_default_project_hermes_bridge",
    "build_default_scratch_runner",
]

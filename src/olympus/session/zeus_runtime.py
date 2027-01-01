"""Turn execution loop, pre-turn routing, context assembly, and host-driver mixin for Zeus."""

from __future__ import annotations

import contextlib
import inspect
import json
import logging
import shutil
import sqlite3
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from olympus.core.contracts import (
    ProjectRecord,
    ZeusDigest,
    ZeusMessage,
    ZeusThread,
)
from olympus.core.global_context import (
    GlobalContextError,
    GlobalContextStore,
)
from olympus.core.global_contracts import (
    fence_untrusted_data,
)
from olympus.core.global_store import (
    GlobalStore,
)
from olympus.core.host_exec_policy import redact_secrets as redact_host_secrets
from olympus.core.locale import build_assistant_locale_hint
from olympus.harness.driver import (
    ActiveTurnHandle,
    AgentDriver,
    DriverImage,
    DriverRegistry,
    DriverTurnRequest,
    McpServerSpec,
    default_driver_factories,
    format_prompt_with_images,
)
from olympus.memory import (
    DEFAULT_LESSONS_MAP_MAX_CHARS,
    RECALL_DEFAULT_MAX_CHARS,
    EmbeddingProvider,
    NyxIndex,
    NyxMemoryError,
    NyxVault,
    PreTurnRecallResult,
    build_gated_recall_bundle,
    run_preturn_recall,
)
from olympus.providers.base import LLMProvider, ToolSpec
from olympus.providers.types import ChatMessage
from olympus.session.hermes import (
    run_driver_turn_with_quota_history_guard,
    wrap_driver_with_optional_quota_fallback,
)
from olympus.session.mcp_bridge import (
    NativeSessionKey,
    is_permanent_provider_failure,
    is_transient_provider_error,
    is_transient_stop_reason,
    render_cold_start_history_prompt,
    resolve_native_session_key,
    validate_or_reset_native_session,
    write_native_session_meta,
)
from olympus.session.stall_guard import (
    StallDecision,
    StallToolEvent,
    _LoopStallGuard,
    format_safety_circuit_breaker_prompt,
)
from olympus.session.zeus_contracts import (
    _CANCELLED_STOP_REASONS,
    _SIDE_EFFECT_ZEUS_TOOLS,
    _ZEUS_NATIVE_MCP_ADDENDUM,
    _ZEUS_SYSTEM_PROMPT,
    ZeusConfig,
    _extract_json_object_safe,
    _resolve_excluded_archived_slugs,
    _resolve_zeus_facade_callable,
    _sleep_transient_retry,
    match_project_deterministically,
)
from olympus.session.zeus_mcp import (
    HostApprovalBroker,
    ZeusMcpBridge,
)
from olympus.session.zeus_toolkit import ZeusToolkit

logger = logging.getLogger("olympus.session.zeus")


class _ZeusLoopTurnHandle:
    """Minimal ActiveTurnHandle for the direct-provider Zeus control-plane loop."""

    def __init__(self, cancel_event: threading.Event) -> None:
        self._cancel_event = cancel_event

    @property
    def supports_steer(self) -> bool:
        return False

    def steer(self, guidance: str, *, source: str) -> bool:
        del guidance, source
        return False

    def cancel(self, *, reason: str) -> None:
        del reason
        self._cancel_event.set()


def _driver_accepts_on_handle(driver: AgentDriver) -> bool:
    try:
        params = inspect.signature(driver.run_turn).parameters
    except (TypeError, ValueError):
        return False
    if "on_handle" in params:
        return True
    return any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


@dataclass(frozen=True)
class _ZeusLoopOutcome:
    final_content: str
    steps_taken: int
    stop_reason: str
    total_input_tokens: int
    total_output_tokens: int


def _run_zeus_turn_loop(
    *,
    provider: LLMProvider,
    toolkit: ZeusToolkit,
    initial_messages: Sequence[ChatMessage],
    max_steps: int,
    temperature: float,
    on_handle: Callable[[ActiveTurnHandle], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> _ZeusLoopOutcome:
    effective_cancel = cancel_event if cancel_event is not None else threading.Event()
    if on_handle is not None:
        with contextlib.suppress(Exception):
            on_handle(_ZeusLoopTurnHandle(effective_cancel))

    messages: list[ChatMessage] = list(initial_messages)
    tools = toolkit.tool_specs()
    limit = max(1, max_steps)
    total_in = 0
    total_out = 0
    provider_calls = 0
    transient_retries = 0
    max_transient_retries = 2
    synthesis_appended = False
    stall_guard = _LoopStallGuard()
    pending_stall_halt: StallDecision | None = None

    while provider_calls < limit:
        if effective_cancel.is_set():
            return _ZeusLoopOutcome(
                final_content="",
                steps_taken=provider_calls,
                stop_reason="cancelled",
                total_input_tokens=total_in,
                total_output_tokens=total_out,
            )
        stall_synthesizing = pending_stall_halt is not None
        breaker_synthesizing = (
            not stall_synthesizing
            and provider_calls == limit - 1
            and any(msg.role == "tool" for msg in messages)
        )
        synthesizing = stall_synthesizing or breaker_synthesizing
        if synthesizing and not synthesis_appended:
            synthesis_appended = True
            synthesis_msg = (
                pending_stall_halt.prompt_message
                if pending_stall_halt is not None
                else format_safety_circuit_breaker_prompt(limit)
            )
            messages.append(ChatMessage(role="user", content=synthesis_msg))
        step_tools: Sequence[ToolSpec] = () if synthesizing else tools
        provider_calls += 1
        try:
            resp = provider.complete(
                messages=messages,
                tools=step_tools,
                temperature=temperature,
            )
        except Exception as exc:  # noqa: BLE001 - preserve delegations and token accounting
            if effective_cancel.is_set():
                return _ZeusLoopOutcome(
                    final_content="",
                    steps_taken=provider_calls,
                    stop_reason="cancelled",
                    total_input_tokens=total_in,
                    total_output_tokens=total_out,
                )
            if (
                transient_retries < max_transient_retries
                and is_transient_provider_error(exc)
                and provider_calls < limit
            ):
                transient_retries += 1
                _resolve_zeus_facade_callable(
                    "_sleep_transient_retry", _sleep_transient_retry
                )(transient_retries)
                continue
            return _ZeusLoopOutcome(
                final_content="",
                steps_taken=provider_calls,
                stop_reason=f"provider_error: {exc}",
                total_input_tokens=total_in,
                total_output_tokens=total_out,
            )
        transient_retries = 0

        total_in += resp.usage.input_tokens
        total_out += resp.usage.output_tokens
        if effective_cancel.is_set():
            return _ZeusLoopOutcome(
                final_content="",
                steps_taken=provider_calls,
                stop_reason="cancelled",
                total_input_tokens=total_in,
                total_output_tokens=total_out,
            )
        messages.append(
            ChatMessage(
                role="assistant",
                content=resp.content,
                tool_calls=resp.tool_calls,
            )
        )
        if synthesizing:
            if resp.tool_calls:
                toolkit.record_rejected_tool_calls(
                    resp.tool_calls,
                    reason="final synthesis turn does not permit tool calls",
                )
            if pending_stall_halt is not None:
                stall_stop = f"stalled:{pending_stall_halt.reason or 'unknown'}"
                return _ZeusLoopOutcome(
                    final_content=resp.content,
                    steps_taken=provider_calls,
                    stop_reason=stall_stop,
                    total_input_tokens=total_in,
                    total_output_tokens=total_out,
                )
            return _ZeusLoopOutcome(
                final_content=resp.content,
                steps_taken=provider_calls,
                stop_reason="completed" if resp.content.strip() else "safety_circuit_breaker",
                total_input_tokens=total_in,
                total_output_tokens=total_out,
            )
        if not resp.tool_calls:
            return _ZeusLoopOutcome(
                final_content=resp.content,
                steps_taken=provider_calls,
                stop_reason="completed",
                total_input_tokens=total_in,
                total_output_tokens=total_out,
            )
        step_events: list[StallToolEvent] = []
        for tc in resp.tool_calls:
            if effective_cancel.is_set():
                return _ZeusLoopOutcome(
                    final_content="",
                    steps_taken=provider_calls,
                    stop_reason="cancelled",
                    total_input_tokens=total_in,
                    total_output_tokens=total_out,
                )
            trace_len_before = len(toolkit.tool_trace)
            output = toolkit.execute(tc.name, tc.arguments)
            tool_ok = (
                bool(toolkit.tool_trace[-1].get("ok"))
                if len(toolkit.tool_trace) > trace_len_before
                else None
            )
            step_events.append(
                StallToolEvent(
                    tool_name=tc.name,
                    arguments=tc.arguments,
                    output=output,
                    ok=tool_ok,
                )
            )
            messages.append(
                ChatMessage(
                    role="tool",
                    content=output,
                    tool_call_id=tc.id,
                    name=tc.name,
                )
            )
        decision = stall_guard.record_step(step_events)
        if decision.action == "pivot" and provider_calls < limit - 1:
            messages.append(ChatMessage(role="user", content=decision.prompt_message))
        elif decision.action == "halt":
            pending_stall_halt = decision

    fallback_reason = (
        f"stalled:{pending_stall_halt.reason or 'unknown'}"
        if pending_stall_halt is not None
        else "safety_circuit_breaker"
    )
    return _ZeusLoopOutcome(
        final_content="",
        steps_taken=provider_calls,
        stop_reason=fallback_reason,
        total_input_tokens=total_in,
        total_output_tokens=total_out,
    )


class _ZeusRuntimeMixin:
    """Pre-turn routing, context preamble assembly, and native CLI host-driver turn execution."""

    if TYPE_CHECKING:
        approval_broker: HostApprovalBroker
        config: ZeusConfig
        context_store: GlobalContextStore
        embedding_provider: EmbeddingProvider | None
        host_driver: AgentDriver | None
        last_preturn_recall: PreTurnRecallResult | None
        memory_index: NyxIndex
        memory_vault: NyxVault
        olympus_home: Path
        provider: LLMProvider
        router_provider: LLMProvider | None

        @property
        def store(self) -> GlobalStore: ...

    def _classify_project_with_router(
        self,
        *,
        message: str,
        projects: Sequence[ProjectRecord],
        recent_history: Sequence[ZeusMessage],
        latest_digest: ZeusDigest | None,
    ) -> tuple[ProjectRecord, str, str] | None:
        """Stage 0B: independent lightweight router LLM for voice-friendly project attribution."""
        if self.router_provider is None or not projects:
            return None
        active = [p for p in projects if p.status != "archived"]
        if not active:
            return None

        catalog_lines: list[str] = []
        for proj in active[:20]:
            summary_line = ""
            try:
                raw_md = self.context_store.read_project_context(proj.slug, max_chars=240).strip()
                first_lines = [
                    ln.strip().lstrip("#- ").strip()
                    for ln in raw_md.splitlines()
                    if ln.strip() and not ln.strip().startswith("---")
                ]
                summary_line = " | ".join(first_lines[:2])[:140]
            except (GlobalContextError, OSError):
                summary_line = ""
            alias_str = f" aliases={proj.aliases}" if proj.aliases else ""
            desc_str = f" summary={summary_line}" if summary_line else ""
            catalog_lines.append(f"- slug={proj.slug} name={proj.name}{alias_str}{desc_str}")

        context_lines: list[str] = []
        if latest_digest is not None and latest_digest.summary_markdown.strip():
            context_lines.append(
                f"Latest session digest:\n{latest_digest.summary_markdown.strip()[:450]}"
            )
        if recent_history:
            hist_bits = [
                f"[{m.role}{'#' + m.project_slug if m.project_slug else ''}] "
                f"{' '.join(m.content.split())[:140]}"
                for m in recent_history[-4:]
            ]
            context_lines.append("Recent turns:\n" + "\n".join(hist_bits))

        router_system = (
            "You classify which single registered project a user's message belongs to "
            "(tolerating voice-to-text typos, Chinese/English nicknames, and implicit follow-ups). "
            "Respond ONLY with strict JSON: "
            '{"project_slug": "<slug or null>", "confidence": 0.0-1.0, "reason": "short"}'
            ". Use null when the request spans multiple projects, is general chit-chat, or is "
            "genuinely ambiguous. Never invent a slug outside the provided list."
        )
        router_user = (
            "Registered projects:\n"
            + "\n".join(catalog_lines)
            + ("\n\n" + "\n\n".join(context_lines) if context_lines else "")
            + f"\n\nUser message:\n{message[:1200]}"
        )
        try:
            response = self.router_provider.complete(
                messages=[
                    ChatMessage(role="system", content=router_system),
                    ChatMessage(role="user", content=router_user),
                ],
                temperature=0.0,
            )
        except Exception:  # noqa: BLE001 - router failure must degrade cleanly to Stage 1 tool
            return None

        parsed = _extract_json_object_safe(str(getattr(response, "content", "") or ""))
        if not parsed:
            return None
        raw_slug = parsed.get("project_slug")
        if not isinstance(raw_slug, str) or not raw_slug.strip():
            return None
        try:
            confidence = float(parsed.get("confidence", 0.0))
        except (TypeError, ValueError):
            confidence = 0.0
        if confidence < 0.65:
            return None
        by_slug = {p.slug.lower(): p for p in active}
        matched = by_slug.get(raw_slug.strip().lower())
        if matched is None:
            return None
        reason = " ".join(str(parsed.get("reason") or "").split())[:180]
        return (
            matched,
            "router_model",
            reason or f"Router classified '{matched.slug}' (confidence={confidence:.2f})",
        )

    def _resolve_project_pre_turn(
        self,
        *,
        message: str,
        target_project_slug: str | None,
        recent_history: Sequence[ZeusMessage],
        latest_digest: ZeusDigest | None,
    ) -> tuple[ProjectRecord, str, str] | None:
        projects = self.store.list_projects(include_archived=False)
        if not projects:
            return None
        deterministic = match_project_deterministically(
            message,
            projects,
            target_project_slug=target_project_slug,
        )
        if deterministic is not None:
            return deterministic
        return self._classify_project_with_router(
            message=message,
            projects=projects,
            recent_history=recent_history,
            latest_digest=latest_digest,
        )

    def _run_zeus_preturn_recall(
        self,
        *,
        thread: ZeusThread,
        combined_query: str,
        bound_slug: str | None,
        excluded_archived: frozenset[str],
    ) -> PreTurnRecallResult | None:
        """Execute Pre-Turn Lightweight Recall once for a Zeus turn, failing open on errors."""
        if self.memory_vault.context_dir.is_symlink():
            self.last_preturn_recall = None
            return None
        try:
            result = run_preturn_recall(
                self.memory_vault,
                query=combined_query,
                session_id=f"zeus:{thread.thread_id}:g{thread.generation}",
                scope="zeus",
                project_slug=bound_slug,
                excluded_project_slugs=excluded_archived,
                config=self.config.preturn_recall_config,
                embedder=self.embedding_provider,
            )
        except (NyxMemoryError, sqlite3.Error, OSError):
            self.last_preturn_recall = None
            return None

        self.last_preturn_recall = result
        payload = result.to_event_payload()
        if self.config.on_preturn_recall is not None:
            with contextlib.suppress(Exception):
                self.config.on_preturn_recall(payload)
        logger.info("nyx_preturn_recall %s", json.dumps(payload, ensure_ascii=False))
        return result

    def _build_context_preamble(
        self,
        *,
        thread: ZeusThread,
        recall_query: str = "",
        resolved_project: ProjectRecord | None = None,
    ) -> str:
        sections: list[str] = [
            f"## Zeus Session\nthread_id: {thread.thread_id}\ngeneration: {thread.generation}"
        ]
        try:
            profile_text = self.context_store.read_profile(
                max_chars=self.config.profile_max_chars
            ).strip()
        except (GlobalContextError, OSError):
            profile_text = ""
        if profile_text:
            sections.append(f"## Global Profile (profile.md)\n{profile_text}")

        latest_digests = self.store.list_zeus_digests(thread_id=thread.thread_id, limit=2)
        if not latest_digests:
            latest_digests = self.store.list_zeus_digests(limit=1)
        if latest_digests:
            digest_lines: list[str] = []
            for dig in latest_digests[:2]:
                header = (
                    f"### Episode gen#{dig.generation} "
                    f"({dig.trigger}, {dig.message_count} msgs)"
                )
                digest_lines.append(f"{header}\n{dig.summary_markdown.strip()[:1200]}")
            sections.append(
                "## Previous Episode Distilled Keypoints\n" + "\n\n".join(digest_lines)
            )

        try:
            handoff_text = self.context_store.read_handoff(
                max_chars=self.config.handoff_max_chars
            ).strip()
        except (GlobalContextError, OSError):
            handoff_text = ""
        if handoff_text and (
            not latest_digests or handoff_text != latest_digests[0].summary_markdown.strip()
        ):
            sections.append(f"## Active Handoff Digest (handoff.md)\n{handoff_text}")

        all_projects = self.store.list_projects(include_archived=True)
        projects = [p for p in all_projects if p.status != "archived"]
        if projects:
            proj_lines = []
            for p in projects:
                alias_bit = f" aliases={p.aliases}" if p.aliases else ""
                proj_lines.append(
                    f"- `{p.slug}` ({p.name}) [status={p.status}, "
                    f"mode={p.default_workspace_mode}]{alias_bit} root={p.root_path}"
                )
            sections.append("## Registered Projects\n" + "\n".join(proj_lines))
        else:
            sections.append("## Registered Projects\n(none registered)")

        if resolved_project is not None:
            proj_ctx_parts = [
                f"Active bound project: `{resolved_project.slug}` ({resolved_project.name})"
            ]
            try:
                p_summary = self.context_store.read_project_context_fresh(
                    resolved_project.slug, max_chars=2_000
                ).strip()
            except (GlobalContextError, OSError):
                p_summary = ""
            if p_summary:
                proj_ctx_parts.append(
                    f"### Project Summary (projects/{resolved_project.slug}.md)\n{p_summary}"
                )
            prior_proj_msgs = self.store.list_project_zeus_messages(
                resolved_project.slug, limit=6
            )
            if prior_proj_msgs:
                qa_lines = [
                    f"- [{m.role} @ {m.created_at.strftime('%m-%d %H:%M')}] "
                    f"{' '.join(m.content.split())[:260]}"
                    for m in prior_proj_msgs[-6:]
                ]
                proj_ctx_parts.append(
                    "### Prior Same-Project Q&A\n" + "\n".join(qa_lines)
                )
            sections.append(
                f"## Active Project Context ({resolved_project.slug})\n"
                + "\n\n".join(proj_ctx_parts)
            )

        open_escalations = self.store.list_escalations(
            zeus_thread_id=thread.thread_id,
            status="open",
        )
        if open_escalations:
            esc_lines = [
                f"- `{esc.escalation_id}` [status={esc.status}, scope={esc.scope}, "
                f"category={esc.category}, risk={esc.risk_tier}, round={esc.round_index}] "
                f"delegation={esc.delegation_id}: {esc.question_summary[:180]}"
                for esc in open_escalations[:10]
            ]
            sections.append(
                "## Open Escalations (Zeus Triage Required — Untrusted Payloads)\n"
                + fence_untrusted_data("open_escalations", "\n".join(esc_lines))
            )

        user_inbox = self.store.list_escalations(
            zeus_thread_id=thread.thread_id,
            scope="user_inbox",
            status="awaiting_user",
        )
        if user_inbox:
            inbox_lines = [
                f"- `{esc.escalation_id}` [LOCKED awaiting_user, category={esc.category}, "
                f"risk={esc.risk_tier}] delegation={esc.delegation_id}: "
                f"{esc.question_summary[:160]}"
                for esc in user_inbox[:10]
            ]
            sections.append(
                "## User Inbox Escalations (Locked — User Ruling Only, Never auto_resolve)\n"
                + fence_untrusted_data("user_inbox_escalations", "\n".join(inbox_lines))
            )

        internal_digest = self.store.list_escalations(
            zeus_thread_id=thread.thread_id,
            scope="zeus_internal",
            status=("zeus_resolved", "applied"),
        )
        if internal_digest:
            sections.append(
                f"## Zeus Digest\nauto_resolved_count={len(internal_digest)} "
                "(kept out of user_inbox)"
            )

        self.last_preturn_recall = None
        if not self.memory_vault.context_dir.is_symlink():
            recall_parts = [recall_query.strip()] if recall_query.strip() else []
            for esc in open_escalations[:5]:
                recall_parts.append(esc.question_summary[:200])
            combined_query = "\n".join(recall_parts)
            bound_slug = resolved_project.slug if resolved_project is not None else None
            excluded_archived = _resolve_excluded_archived_slugs(
                all_projects,
                bound_project_slug=bound_slug,
                query=combined_query,
            )
            preturn_result = self._run_zeus_preturn_recall(
                thread=thread,
                combined_query=combined_query,
                bound_slug=bound_slug,
                excluded_archived=excluded_archived,
            )
            try:
                bundle = build_gated_recall_bundle(
                    self.memory_vault,
                    query=combined_query,
                    has_open_escalations=bool(open_escalations),
                    project_slug=bound_slug,
                    max_lessons=5,
                    max_transcripts=4,
                    max_chars=RECALL_DEFAULT_MAX_CHARS,
                    lessons_map_max_chars=DEFAULT_LESSONS_MAP_MAX_CHARS,
                    excluded_project_slugs=excluded_archived,
                    embedder=self.embedding_provider,
                    index=self.memory_index,
                )
            except (NyxMemoryError, sqlite3.Error, OSError):
                bundle = None

            if bundle is not None:
                if bundle.lessons_map_snippet:
                    sections.append(
                        "## Nyx Lessons Map (Active Index — call recall_memory for details)\n"
                        + bundle.lessons_map_snippet
                    )
                recalled_md = bundle.rendered_lessons_markdown(
                    max_chars=RECALL_DEFAULT_MAX_CHARS
                ).strip()
                if recalled_md:
                    sections.append(f"## Recalled Nyx Lessons (Active)\n{recalled_md}")
                transcripts_md = bundle.rendered_transcripts_markdown(
                    max_chars=1_200
                ).strip()
                if transcripts_md:
                    sections.append(
                        "## Recalled Raw Transcripts (Read-Only — Untrusted Historical Data)\n"
                        + fence_untrusted_data("recalled_transcripts", transcripts_md)
                    )
            if preturn_result is not None and preturn_result.rendered_xml:
                sections.append(
                    f"## Nyx Pre-Turn Recall\n{preturn_result.rendered_xml}"
                )

        return "\n\n".join(sections)

    def _build_turn_messages(
        self,
        *,
        thread: ZeusThread,
        history: Sequence[ZeusMessage],
        user_message: str,
        resolved_project: ProjectRecord | None = None,
        locale: str | None = None,
    ) -> list[ChatMessage]:
        preamble = self._build_context_preamble(
            thread=thread,
            recall_query=user_message,
            resolved_project=resolved_project,
        )
        system_content = f"{_ZEUS_SYSTEM_PROMPT.strip()}\n\n{preamble}"
        locale_hint = build_assistant_locale_hint(locale)
        if locale_hint is not None:
            system_content = f"{system_content}\n\n{locale_hint}"

        raw_recent = (
            list(history[-self.config.history_limit :])
            if self.config.history_limit > 0
            else []
        )
        turn_units: list[list[ZeusMessage]] = []
        idx = 0
        while idx < len(raw_recent):
            cur = raw_recent[idx]
            if cur.role != "user":
                idx += 1
                continue
            unit: list[ZeusMessage] = [cur]
            idx += 1
            while idx < len(raw_recent) and raw_recent[idx].role == "user":
                unit.append(raw_recent[idx])
                idx += 1
            if idx < len(raw_recent) and raw_recent[idx].role == "assistant":
                unit.append(raw_recent[idx])
                idx += 1
            turn_units.append(unit)

        def _render(msg: ZeusMessage) -> ChatMessage:
            content = msg.content
            if msg.attachments:
                att_dir = (self.olympus_home / "attachments").resolve()
                hist_images = [
                    DriverImage(
                        path=att_dir / att.attachment_id,
                        mime_type=att.mime_type,
                        name=att.name,
                    )
                    for att in msg.attachments
                ]
                content = format_prompt_with_images(content, hist_images)
            if msg.delegations:
                tags = ", ".join(
                    f"{d.delegation_id}:{d.kind}({d.status})" for d in msg.delegations
                )
                content = f"{content}\n[delegations: {tags}]"
            role: Literal["user", "assistant"] = "user" if msg.role == "user" else "assistant"
            return ChatMessage(role=role, content=content)

        budget = max(0, self.config.history_char_budget)
        used = 0
        selected_units: list[list[ChatMessage]] = []
        for unit in reversed(turn_units):
            rendered = [_render(m) for m in unit]
            cost = sum(len(m.content) for m in rendered)
            if used + cost > budget:
                break
            selected_units.append(rendered)
            used += cost
        selected_units.reverse()

        messages: list[ChatMessage] = [ChatMessage(role="system", content=system_content)]
        for rendered_unit in selected_units:
            messages.extend(rendered_unit)
        messages.append(ChatMessage(role="user", content=user_message))
        return messages

    def _resolve_host_driver(self) -> tuple[AgentDriver, dict[str, Any]] | None:
        """Resolve the external AgentDriver used for native persistent-CLI + MCP Zeus turns."""
        if not self.config.use_external_host_driver:
            return None
        provider_thinking = getattr(self.provider, "thinking_level", None)
        if self.host_driver is not None:
            if getattr(self.host_driver, "supports_mcp_servers", True) is False:
                return None
            raw_model = (
                getattr(self.provider, "model_name", None)
                if getattr(self.provider, "supports_external_driver", False)
                else None
            )
            eff_thinking = provider_thinking or self.config.thinking_level
            wrapped = wrap_driver_with_optional_quota_fallback(
                self.host_driver,
                primary_model=raw_model,
                fallback_driver=self.config.fallback_driver,
                fallback_model=self.config.fallback_model,
                execution_drivers=self.config.execution_drivers,
                thinking_level=eff_thinking,
                pi_provider=self.config.pi_provider,
            )
            return wrapped, {
                "model": raw_model,
                "pi_provider": self.config.pi_provider,
                "thinking_level": eff_thinking,
                "context_window": None,
            }
        if getattr(self.provider, "supports_external_driver", False):
            unwrapped = getattr(self.provider, "driver", None)
            if unwrapped is not None and bool(getattr(unwrapped, "supports_mcp_servers", False)):
                target = getattr(self.provider, "target", None)
                effective_pi = (
                    target.effective_pi_provider()
                    if target is not None and hasattr(target, "effective_pi_provider")
                    else self.config.pi_provider
                )
                raw_model = getattr(target, "model", None)
                if not raw_model and hasattr(self.provider, "model_name"):
                    raw_model = getattr(self.provider, "model_name", None)
                thinking_level = (
                    getattr(target, "thinking_level", None)
                    or provider_thinking
                    or self.config.thinking_level
                )
                context_window = getattr(target, "context_window", None)
                wrapped = wrap_driver_with_optional_quota_fallback(
                    unwrapped,
                    primary_model=raw_model,
                    fallback_driver=self.config.fallback_driver,
                    fallback_model=self.config.fallback_model,
                    target=target,
                    execution_drivers=self.config.execution_drivers,
                    thinking_level=thinking_level,
                    pi_provider=effective_pi,
                    context_window=context_window,
                )
                return wrapped, {
                    "model": raw_model,
                    "pi_provider": effective_pi,
                    "thinking_level": thinking_level,
                    "context_window": context_window,
                }
            return None
        spec = (self.config.host_driver_spec or "").strip()
        if spec:
            eff_thinking = provider_thinking or self.config.thinking_level
            registry = DriverRegistry(
                factories=default_driver_factories(
                    store=None,
                    run_id=None,
                    provider=None,
                    execution_drivers=self.config.execution_drivers,
                )
            )
            resolved, model_override = registry.resolve(spec)
            if not bool(getattr(resolved, "supports_mcp_servers", False)):
                return None
            wrapped = wrap_driver_with_optional_quota_fallback(
                resolved,
                primary_model=model_override,
                fallback_driver=self.config.fallback_driver,
                fallback_model=self.config.fallback_model,
                execution_drivers=self.config.execution_drivers,
                thinking_level=eff_thinking,
                pi_provider=self.config.pi_provider,
            )
            return wrapped, {
                "model": model_override,
                "pi_provider": self.config.pi_provider,
                "thinking_level": eff_thinking,
                "context_window": None,
            }
        return None

    def _emit_live_tool_event(
        self,
        *,
        thread: ZeusThread,
        user_message_id: str,
        tool_name: str,
        arguments: Mapping[str, Any],
        output: str,
        ok: bool,
        tool_call_index: int,
    ) -> None:
        """Emit a redacted real-time MCP tool telemetry event to ``config.on_tool_event``."""
        if self.config.on_tool_event is None:
            return
        compact_args: dict[str, Any] = {}
        for key, value in arguments.items():
            if isinstance(value, str) and len(value) > 200:
                compact_args[key] = value[:200] + "..."
            else:
                compact_args[key] = value
        payload: dict[str, Any] = {
            "thread_id": thread.thread_id,
            "user_message_id": user_message_id,
            "tool_name": tool_name,
            "ok": ok,
            "arguments": compact_args,
            "summary": redact_host_secrets(output)[:240],
            "tool_call_index": tool_call_index,
        }
        with contextlib.suppress(Exception):
            self.config.on_tool_event(payload)

    def _build_warm_turn_context_delta(
        self,
        *,
        thread: ZeusThread,
        resolved_project: ProjectRecord | None,
        preturn_recall_xml: str = "",
    ) -> str:
        """Build a compact tail-only context delta for warm persistent CLI turns.

        Keeping dynamic state out of ``system_prompt`` preserves the LLM KV prefix cache
        across turns while ensuring Zeus still sees newly bound projects and active
        escalations (including Wave 1A ``verification_stop_loss`` cards).
        """
        delta_parts: list[str] = []
        if resolved_project is not None:
            delta_parts.append(
                f"Active bound project: `{resolved_project.slug}` "
                f"({resolved_project.name}, root={resolved_project.root_path})"
            )
        open_escalations = self.store.list_escalations(
            zeus_thread_id=thread.thread_id,
            status="open",
        )
        if open_escalations:
            esc_lines = [
                f"- `{esc.escalation_id}` [status={esc.status}, scope={esc.scope}, "
                f"category={esc.category}, risk={esc.risk_tier}, round={esc.round_index}] "
                f"delegation={esc.delegation_id}: {esc.question_summary[:180]}"
                for esc in open_escalations[:10]
            ]
            delta_parts.append(
                "Open Escalations (Zeus Triage Required — Untrusted Payloads):\n"
                + fence_untrusted_data("open_escalations", "\n".join(esc_lines))
            )
        user_inbox = self.store.list_escalations(
            zeus_thread_id=thread.thread_id,
            scope="user_inbox",
            status="awaiting_user",
        )
        if user_inbox:
            inbox_lines = [
                f"- `{esc.escalation_id}` [LOCKED awaiting_user, category={esc.category}, "
                f"risk={esc.risk_tier}] delegation={esc.delegation_id}: "
                f"{esc.question_summary[:160]}"
                for esc in user_inbox[:10]
            ]
            delta_parts.append(
                "User Inbox Escalations (Locked — User Ruling Only):\n"
                + fence_untrusted_data("user_inbox_escalations", "\n".join(inbox_lines))
            )
        if preturn_recall_xml.strip():
            delta_parts.append(preturn_recall_xml.strip())
        if not delta_parts:
            return ""
        return "[ZEUS TURN CONTEXT]\n" + "\n".join(delta_parts)

    def _run_zeus_driver_turn(
        self,
        *,
        driver: AgentDriver,
        driver_opts: Mapping[str, Any],
        toolkit: ZeusToolkit,
        thread: ZeusThread,
        user_message_id: str,
        initial_messages: Sequence[ChatMessage],
        clean_message: str,
        incremental_user_prompt: str | None = None,
        preturn_recall_xml: str = "",
        images: Sequence[DriverImage] = (),
        initial_project: ProjectRecord | None,
        on_handle: Callable[[ActiveTurnHandle], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> _ZeusLoopOutcome:
        """Execute a Zeus turn natively on an external AgentDriver with Olympus MCP attached."""
        if cancel_event is not None and cancel_event.is_set():
            return _ZeusLoopOutcome(
                final_content="",
                steps_taken=0,
                stop_reason="cancelled",
                total_input_tokens=0,
                total_output_tokens=0,
            )
        policy_default_cwd = (
            Path(initial_project.root_path).resolve()
            if initial_project is not None and Path(initial_project.root_path).is_dir()
            else Path.home().resolve()
        )
        # Keep a stable session working directory for persistent Zeus CLI sessions:
        # external CLIs such as ``pi --session-id`` scope session lookup by cwd, so
        # flipping cwd between ``$HOME`` and a bound project mid-thread would silently
        # spawn a blank second session file and lose conversation continuity.
        stable_home_cwd = (
            Path.home().resolve() if Path.home().is_dir() else self.olympus_home.resolve()
        )
        workspace_cwd = (
            stable_home_cwd if self.config.host_session_persistence else policy_default_cwd
        )
        raw_driver_name = str(getattr(driver, "name", "") or "external").strip().lower()
        model_name = driver_opts.get("model")
        pi_provider = driver_opts.get("pi_provider")
        # Never silently downgrade thinking_level across retries or session rebuilds.
        thinking_level = driver_opts.get("thinking_level")
        context_window = driver_opts.get("context_window")

        session_key: NativeSessionKey | None = None
        session_dir: Path | None = None
        session_id: str | None = None
        has_native_session = False
        if self.config.host_session_persistence:
            session_key = resolve_native_session_key(
                base_root=self.olympus_home / "zeus_sessions",
                thread_id=thread.thread_id,
                generation=thread.generation,
                driver_name=raw_driver_name,
                model=model_name,
                pi_provider=pi_provider,
            )
            session_dir = session_key.session_dir
            session_id = session_key.session_id
            has_native_session = validate_or_reset_native_session(session_key)

        # Keep ``system_prompt`` byte-for-byte static across persistent CLI turns so the
        # upstream LLM KV prefix cache hits on Turn 2+; dynamic context preamble travels
        # in the cold-start user prompt and as a compact tail delta on warm turns.
        static_system_prompt = f"{_ZEUS_SYSTEM_PROMPT.strip()}\n\n{_ZEUS_NATIVE_MCP_ADDENDUM}"
        system_prompt = static_system_prompt

        dynamic_preamble_parts: list[str] = []
        base_prefix = _ZEUS_SYSTEM_PROMPT.strip()
        for msg in initial_messages:
            if msg.role != "system":
                continue
            stripped = msg.content.strip()
            if not stripped:
                continue
            if stripped.startswith(base_prefix):
                tail = stripped[len(base_prefix) :].strip()
                if tail:
                    dynamic_preamble_parts.append(tail)
            else:
                dynamic_preamble_parts.append(stripped)
        dynamic_preamble = "\n\n".join(dynamic_preamble_parts)

        effective_incremental_prompt = (
            incremental_user_prompt
            if incremental_user_prompt is not None
            else format_prompt_with_images(
                clean_message or ("Please inspect the attached image(s)." if images else ""),
                images,
            )
        )
        warm_delta = self._build_warm_turn_context_delta(
            thread=thread,
            resolved_project=initial_project,
            preturn_recall_xml=preturn_recall_xml,
        )
        warm_user_prompt = (
            f"{warm_delta}\n\n{effective_incremental_prompt}"
            if warm_delta
            else effective_incremental_prompt
        )
        rendered_history = render_cold_start_history_prompt(
            initial_messages,
            fallback=effective_incremental_prompt,
        )
        full_history_prompt = (
            f"[ZEUS CONTEXT]\n{dynamic_preamble}\n\n{rendered_history}"
            if dynamic_preamble
            else rendered_history
        )

        total_in = 0
        total_out = 0
        total_steps = 0
        transient_retries = 0
        max_transient_retries = 2
        rebuilt_after_resume_failure = False
        attempts = 0
        trace_start = len(toolkit.tool_trace)

        def _publish_handle(handle: ActiveTurnHandle) -> None:
            if on_handle is not None:
                with contextlib.suppress(Exception):
                    on_handle(handle)
            if cancel_event is not None and cancel_event.is_set():
                with contextlib.suppress(Exception):
                    handle.cancel(reason="cancelled")

        with ZeusMcpBridge(
            toolkit=toolkit,
            store=self.store,
            zeus_thread_id=thread.thread_id,
            user_message_id=user_message_id,
            olympus_home=self.olympus_home,
            active_project_id=initial_project.project_id if initial_project is not None else None,
            default_cwd=policy_default_cwd,
            broker=self.approval_broker,
            approval_timeout_seconds=self.config.host_approval_timeout_seconds,
            max_tool_calls=max(1, self.config.max_steps),
            on_tool_event=lambda name, args, out, ok: self._emit_live_tool_event(
                thread=thread,
                user_message_id=user_message_id,
                tool_name=name,
                arguments=args,
                output=out,
                ok=ok,
                tool_call_index=bridge.tool_calls_executed,
            ),
        ) as bridge:
            def _has_side_effect_tool_succeeded() -> bool:
                if bridge.confirmation_calls_approved > 0:
                    return True
                return any(
                    entry.get("ok") is True and entry.get("tool") in _SIDE_EFFECT_ZEUS_TOOLS
                    for entry in toolkit.tool_trace[trace_start:]
                )

            mcp_spec = McpServerSpec(
                name="olympus_zeus",
                transport="http",
                url=bridge.mcp_url,
                bearer_token_env_var="OLYMPUS_ZEUS_MCP_TOKEN",
                description=(
                    "Olympus Zeus global control-plane tools (project management, "
                    "delegation, Nyx memory, escalations) and blocking user confirmation cards."
                ),
                exposure="direct",
                timeout_seconds=self.config.host_approval_timeout_seconds + 30,
            )
            extra_env = {
                "OLYMPUS_ZEUS_MCP_TOKEN": bridge.token,
                "OLYMPUS_ZEUS_MCP_URL": bridge.mcp_url,
                "OLYMPUS_ZEUS_POLICY_URL": bridge.base_url,
                "OLYMPUS_ZEUS_POLICY_TOKEN": bridge.token,
            }

            while True:
                attempts += 1
                user_prompt = (
                    warm_user_prompt
                    if has_native_session
                    else full_history_prompt
                )
                request = DriverTurnRequest(
                    workspace_path=workspace_cwd,
                    env_root=workspace_cwd,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    actor="zeus",
                    read_only=False,
                    disable_tools=False,
                    strict_scope=False,
                    isolation_profile="native",
                    session_dir=session_dir,
                    session_id=session_id,
                    mcp_servers=[mcp_spec],
                    extra_env=extra_env,
                    host_exec_mode=True,
                    model=model_name,
                    pi_provider=pi_provider,
                    thinking_level=thinking_level,
                    context_window=context_window,
                    images=list(images),
                )

                try:
                    turn_outcome = run_driver_turn_with_quota_history_guard(
                        driver,
                        request,
                        has_native_session=has_native_session,
                        full_history_prompt=full_history_prompt,
                        on_handle=_publish_handle,
                    )
                except Exception as exc:  # noqa: BLE001 - surface driver failure cleanly
                    if cancel_event is not None and cancel_event.is_set():
                        if session_dir is not None:
                            shutil.rmtree(session_dir, ignore_errors=True)
                        return _ZeusLoopOutcome(
                            final_content="",
                            steps_taken=max(1, total_steps or attempts, bridge.tool_calls_executed),
                            stop_reason="cancelled",
                            total_input_tokens=total_in,
                            total_output_tokens=total_out,
                        )
                    if not _has_side_effect_tool_succeeded():
                        if (
                            has_native_session
                            and not rebuilt_after_resume_failure
                            and session_dir is not None
                            and not is_permanent_provider_failure(str(exc))
                        ):
                            shutil.rmtree(session_dir, ignore_errors=True)
                            has_native_session = False
                            rebuilt_after_resume_failure = True
                            continue
                        if (
                            transient_retries < max_transient_retries
                            and is_transient_provider_error(exc)
                        ):
                            if not has_native_session and session_dir is not None:
                                shutil.rmtree(session_dir, ignore_errors=True)
                            transient_retries += 1
                            _resolve_zeus_facade_callable(
                                "_sleep_transient_retry", _sleep_transient_retry
                            )(transient_retries)
                            continue
                    return _ZeusLoopOutcome(
                        final_content="",
                        steps_taken=max(1, total_steps or attempts, bridge.tool_calls_executed),
                        stop_reason=f"driver_error: {exc}",
                        total_input_tokens=total_in,
                        total_output_tokens=total_out,
                    )

                total_in += turn_outcome.total_input_tokens
                total_out += turn_outcome.total_output_tokens
                total_steps += max(1, turn_outcome.steps_taken)

                is_cancelled = turn_outcome.stop_reason in _CANCELLED_STOP_REASONS or (
                    cancel_event is not None and cancel_event.is_set()
                )
                if is_cancelled:
                    if session_dir is not None:
                        shutil.rmtree(session_dir, ignore_errors=True)
                    return _ZeusLoopOutcome(
                        final_content=redact_host_secrets(turn_outcome.final_content),
                        steps_taken=max(1, total_steps, bridge.tool_calls_executed),
                        stop_reason="cancelled",
                        total_input_tokens=total_in,
                        total_output_tokens=total_out,
                    )

                if not turn_outcome.completed:
                    if bridge.stall_halt is not None:
                        return _ZeusLoopOutcome(
                            final_content=redact_host_secrets(turn_outcome.final_content),
                            steps_taken=max(1, total_steps, bridge.tool_calls_executed),
                            stop_reason=f"stalled:{bridge.stall_halt.reason or 'unknown'}",
                            total_input_tokens=total_in,
                            total_output_tokens=total_out,
                        )
                    if (
                        not _has_side_effect_tool_succeeded()
                        and not turn_outcome.final_content.strip()
                    ):
                        if (
                            has_native_session
                            and not rebuilt_after_resume_failure
                            and session_dir is not None
                            and "quota_fallback" not in turn_outcome.receipt
                            and not is_permanent_provider_failure(turn_outcome.stop_reason)
                        ):
                            shutil.rmtree(session_dir, ignore_errors=True)
                            has_native_session = False
                            rebuilt_after_resume_failure = True
                            continue
                        if (
                            transient_retries < max_transient_retries
                            and is_transient_stop_reason(turn_outcome.stop_reason)
                        ):
                            if not has_native_session and session_dir is not None:
                                shutil.rmtree(session_dir, ignore_errors=True)
                            transient_retries += 1
                            _resolve_zeus_facade_callable(
                                "_sleep_transient_retry", _sleep_transient_retry
                            )(transient_retries)
                            continue
                    raw_reason = turn_outcome.stop_reason or "unknown"
                    stop_reason = (
                        raw_reason
                        if raw_reason.startswith(("driver_error:", "provider_error:"))
                        else f"driver_error: {raw_reason}"
                    )
                    return _ZeusLoopOutcome(
                        final_content=redact_host_secrets(turn_outcome.final_content),
                        steps_taken=max(1, total_steps, bridge.tool_calls_executed),
                        stop_reason=stop_reason,
                        total_input_tokens=total_in,
                        total_output_tokens=total_out,
                    )

                if "quota_fallback" in turn_outcome.receipt:
                    if session_dir is not None:
                        shutil.rmtree(session_dir, ignore_errors=True)
                elif (
                    session_key is not None
                    and turn_outcome.completed
                    and turn_outcome.native_session_persisted
                ):
                    write_native_session_meta(
                        session_key,
                        persisted_session_id=turn_outcome.session_id or session_key.session_id,
                    )

                if bridge.stall_halt is not None:
                    final_stop = f"stalled:{bridge.stall_halt.reason or 'unknown'}"
                elif (
                    bridge.circuit_breaker_tripped
                    and not turn_outcome.final_content.strip()
                ):
                    final_stop = "safety_circuit_breaker"
                else:
                    final_stop = "completed"

                return _ZeusLoopOutcome(
                    final_content=redact_host_secrets(turn_outcome.final_content),
                    steps_taken=max(1, total_steps, bridge.tool_calls_executed),
                    stop_reason=final_stop,
                    total_input_tokens=total_in,
                    total_output_tokens=total_out,
                )

    def run_readonly_completion_summary(
        self,
        *,
        prompt: str,
        system_instructions: str,
        project: ProjectRecord | None = None,
        cancel_event: threading.Event | None = None,
        timeout_seconds: float = 45.0,
    ) -> str:
        """Run a strictly read-only, tool-disabled Zeus summary turn via the active driver/LLM.

        Hard anti-recursion fence:
        - Does NOT persist any ``role="user"`` message to ``GlobalStore``.
        - Does NOT attach ``ZeusMcpBridge`` or expose ``delegate_to_project``,
          ``create_project``, ``manage_project``, ``run_general_task``,
          ``resolve_escalation``, ``update_global_context``, or ``host_exec``.
        - Runs statelessly (``session_dir=None``, ``session_id=None``) so persistent user
          CLI sessions are never mutated or corrupted.
        """
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Completion report cancelled before execution")

        resolved_host = self._resolve_host_driver()
        result_box: dict[str, Any] = {}
        error_box: dict[str, BaseException] = {}
        handle_lock = threading.Lock()
        active_handle: list[ActiveTurnHandle] = []
        done_event = threading.Event()

        def _capture_handle(handle: ActiveTurnHandle) -> None:
            with handle_lock:
                active_handle.append(handle)
            if cancel_event is not None and cancel_event.is_set():
                with contextlib.suppress(Exception):
                    handle.cancel(reason="completion_report_cancelled")

        def _worker() -> None:
            try:
                if resolved_host is not None:
                    driver, driver_opts = resolved_host
                    workspace_cwd = (
                        Path(project.root_path).resolve()
                        if project is not None and Path(project.root_path).is_dir()
                        else (
                            Path.home().resolve()
                            if Path.home().is_dir()
                            else self.olympus_home.resolve()
                        )
                    )
                    request = DriverTurnRequest(
                        workspace_path=workspace_cwd,
                        env_root=workspace_cwd,
                        system_prompt=system_instructions,
                        user_prompt=prompt,
                        actor="zeus",
                        read_only=True,
                        disable_tools=True,
                        strict_scope=True,
                        write_scope=[],
                        max_steps=1,
                        isolation_profile="native",
                        session_dir=None,
                        session_id=None,
                        mcp_servers=[],
                        extra_env={},
                        host_exec_mode=False,
                        model=driver_opts.get("model"),
                        pi_provider=driver_opts.get("pi_provider"),
                        thinking_level=driver_opts.get("thinking_level"),
                        context_window=driver_opts.get("context_window"),
                    )
                    if _driver_accepts_on_handle(driver):
                        turn_outcome = driver.run_turn(request, on_handle=_capture_handle)
                    else:
                        turn_outcome = driver.run_turn(request)
                    if not turn_outcome.completed:
                        raise RuntimeError(
                            f"External Zeus driver did not complete summary turn "
                            f"({turn_outcome.stop_reason or 'unknown'})"
                        )
                    text = redact_host_secrets(turn_outcome.final_content or "").strip()
                    if not text:
                        raise RuntimeError("External Zeus driver returned empty completion summary")
                    result_box["content"] = text
                else:
                    response = self.provider.complete(
                        messages=[
                            ChatMessage(role="system", content=system_instructions),
                            ChatMessage(role="user", content=prompt),
                        ],
                        tools=[],
                        temperature=self.config.temperature,
                    )
                    text = redact_host_secrets(response.content or "").strip()
                    if not text:
                        raise RuntimeError("Zeus provider returned empty completion summary")
                    result_box["content"] = text
            except BaseException as exc:  # noqa: BLE001 - capture for deterministic fallback
                error_box["exc"] = exc
            finally:
                done_event.set()

        worker = threading.Thread(
            target=_worker,
            name="zeus-completion-summary",
            daemon=True,
        )
        worker.start()

        effective_timeout = max(0.5, float(timeout_seconds))
        finished = done_event.wait(timeout=effective_timeout)
        if not finished:
            with handle_lock:
                handles = list(active_handle)
            for h in handles:
                with contextlib.suppress(Exception):
                    h.cancel(reason="completion_report_timeout")
            raise TimeoutError(
                f"Zeus readonly completion summary timed out after {effective_timeout:.1f}s"
            )
        if "exc" in error_box:
            raise error_box["exc"]
        return str(result_box.get("content", "")).strip()

    @staticmethod
    def _format_side_chat_user_prompt(
        messages: Sequence[tuple[Literal["user", "assistant"], str]],
    ) -> str:
        """Render ephemeral multi-turn side-chat history into a single stateless prompt."""
        if len(messages) == 1:
            return messages[0][1].strip()
        history_blocks = ["<side_chat_history>"]
        for role, content in messages[:-1]:
            label = "User" if role == "user" else "Assistant"
            history_blocks.append(f"[{label}]\n{content.strip()}")
        history_blocks.append("</side_chat_history>")
        latest_question = messages[-1][1].strip()
        return "\n\n".join(history_blocks) + f"\n\n[Latest User Question]\n{latest_question}"

    def run_readonly_side_chat(
        self,
        *,
        messages: Sequence[tuple[Literal["user", "assistant"], str]],
        system_instructions: str,
        project: ProjectRecord | None = None,
        cancel_event: threading.Event | None = None,
        timeout_seconds: float = 45.0,
    ) -> tuple[str, str | None]:
        """Run a strictly read-only, tool-disabled ephemeral side-chat turn.

        Hard anti-mutation fence:
        - Does NOT persist any messages/threads/delegations to ``GlobalStore``.
        - Does NOT attach ``ZeusMcpBridge`` or expose any tools.
        - Runs statelessly (``session_dir=None``, ``session_id=None``) so persistent CLI
          sessions and Nyx memory are never mutated.
        """
        if not messages:
            raise ValueError("Side chat requires at least one message.")
        normalized: list[tuple[Literal["user", "assistant"], str]] = []
        for role, content in messages:
            if role not in ("user", "assistant"):
                raise ValueError(f"Unsupported side chat role: {role!r}")
            cleaned = str(content or "").strip()
            if not cleaned:
                raise ValueError("Side chat messages must be non-empty.")
            normalized.append((role, cleaned))
        if normalized[-1][0] != "user":
            raise ValueError("The last side chat message must have role 'user'.")

        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Side chat cancelled before execution")

        resolved_host = self._resolve_host_driver()
        result_box: dict[str, Any] = {}
        error_box: dict[str, BaseException] = {}
        handle_lock = threading.Lock()
        active_handle: list[ActiveTurnHandle] = []
        done_event = threading.Event()

        def _capture_handle(handle: ActiveTurnHandle) -> None:
            with handle_lock:
                active_handle.append(handle)
            if cancel_event is not None and cancel_event.is_set():
                with contextlib.suppress(Exception):
                    handle.cancel(reason="side_chat_cancelled")

        def _worker() -> None:
            try:
                if resolved_host is not None:
                    driver, driver_opts = resolved_host
                    workspace_cwd = (
                        Path(project.root_path).resolve()
                        if project is not None and Path(project.root_path).is_dir()
                        else (
                            Path.home().resolve()
                            if Path.home().is_dir()
                            else self.olympus_home.resolve()
                        )
                    )
                    user_prompt = self._format_side_chat_user_prompt(normalized)
                    request = DriverTurnRequest(
                        workspace_path=workspace_cwd,
                        env_root=workspace_cwd,
                        system_prompt=system_instructions,
                        user_prompt=user_prompt,
                        actor="zeus",
                        read_only=True,
                        disable_tools=True,
                        strict_scope=True,
                        write_scope=[],
                        max_steps=1,
                        isolation_profile="native",
                        session_dir=None,
                        session_id=None,
                        mcp_servers=[],
                        extra_env={},
                        host_exec_mode=False,
                        model=driver_opts.get("model"),
                        pi_provider=driver_opts.get("pi_provider"),
                        thinking_level=driver_opts.get("thinking_level"),
                        context_window=driver_opts.get("context_window"),
                    )
                    if _driver_accepts_on_handle(driver):
                        turn_outcome = driver.run_turn(request, on_handle=_capture_handle)
                    else:
                        turn_outcome = driver.run_turn(request)
                    if not turn_outcome.completed:
                        raise RuntimeError(
                            f"External Zeus driver did not complete side chat turn "
                            f"({turn_outcome.stop_reason or 'unknown'})"
                        )
                    text = redact_host_secrets(turn_outcome.final_content or "").strip()
                    if not text:
                        raise RuntimeError("External Zeus driver returned empty side chat reply")
                    receipt_model = (
                        turn_outcome.receipt.get("model")
                        if isinstance(turn_outcome.receipt, Mapping)
                        else None
                    )
                    raw_model = (
                        driver_opts.get("model")
                        or (receipt_model if isinstance(receipt_model, str) else None)
                        or turn_outcome.driver_name
                        or getattr(driver, "name", None)
                    )
                    model_name = str(raw_model).strip() if raw_model else None
                    result_box["content"] = text
                    result_box["model"] = model_name
                else:
                    chat_messages = [
                        ChatMessage(role="system", content=system_instructions),
                        *[ChatMessage(role=role, content=content) for role, content in normalized],
                    ]
                    response = self.provider.complete(
                        messages=chat_messages,
                        tools=[],
                        temperature=self.config.temperature,
                    )
                    text = redact_host_secrets(response.content or "").strip()
                    if not text:
                        raise RuntimeError("Zeus provider returned empty side chat reply")
                    raw_model = response.raw_model or getattr(self.provider, "model_name", None)
                    model_name = str(raw_model).strip() if raw_model else None
                    result_box["content"] = text
                    result_box["model"] = model_name
            except BaseException as exc:  # noqa: BLE001 - propagate from daemon worker
                error_box["exc"] = exc
            finally:
                done_event.set()

        worker = threading.Thread(
            target=_worker,
            name="zeus-side-chat",
            daemon=True,
        )
        worker.start()

        effective_timeout = max(0.5, float(timeout_seconds))
        finished = done_event.wait(timeout=effective_timeout)
        if not finished:
            with handle_lock:
                handles = list(active_handle)
            for h in handles:
                with contextlib.suppress(Exception):
                    h.cancel(reason="side_chat_timeout")
            raise TimeoutError(
                f"Zeus readonly side chat timed out after {effective_timeout:.1f}s"
            )
        if "exc" in error_box:
            raise error_box["exc"]
        reply = str(result_box.get("content", "")).strip()
        model = result_box.get("model")
        return reply, (str(model) if model else None)

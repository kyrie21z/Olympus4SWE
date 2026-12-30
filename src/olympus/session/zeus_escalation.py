"""Escalation materialization, ruling adjudication, and inbox mixin for ZeusService."""

from __future__ import annotations

import contextlib
import hashlib
import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from olympus.core.contracts import (
    DelegationRecord,
    DelegationStatus,
    ProjectRecord,
    new_id,
)
from olympus.core.global_context import (
    GlobalContextStore,
)
from olympus.core.global_contracts import (
    FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
    HOST_EXEC_APPROVAL_PAUSE_KIND,
    LOCKED_ESCALATION_REFRAME_PAUSE_KINDS,
    MAX_ESCALATION_ROUNDS,
    EscalationCategory,
    EscalationPacket,
    EscalationRiskTier,
    EscalationRuling,
    FourAgentSpecPreview,
    PostApproveAction,
    check_auto_resolve_allowed,
    check_bounce_allowed,
    classify_escalation_risk_and_category,
    fence_untrusted_data,
    format_symmetric_user_card,
    is_valid_grounding_ref,
    sanitize_escalation_summary_and_options,
    sanitize_reframed_question_summary,
)
from olympus.core.global_store import (
    EscalationConflictError,
    GlobalStore,
)
from olympus.core.locale import normalize_locale
from olympus.memory import (
    NyxMemoryError,
    NyxVault,
    ZeusRulingOverride,
)
from olympus.session.hermes import (
    active_delegation_scope,
)
from olympus.session.zeus_contracts import (
    AsyncBridgeCompletionCallback,
    AsyncDelegationCompletionEvent,
    EscalationResumeBridge,
    ZeusProjectDelegationResult,
    _build_in_flight_ruling_summary,
    logger,
)
from olympus.session.zeus_mcp import (
    HostApprovalBroker,
)


class _ZeusEscalationMixin:
    """Escalation packet materialization, ruling adjudication, downward push, and inbox APIs."""

    if TYPE_CHECKING:
        approval_broker: HostApprovalBroker
        context_store: GlobalContextStore
        escalation_resume_bridge: EscalationResumeBridge
        memory_vault: NyxVault
        _on_delegation_completion: AsyncBridgeCompletionCallback | None

        @property
        def store(self) -> GlobalStore: ...

    def _handle_async_bridge_escalation(
        self,
        project: ProjectRecord,
        delegation_id: str,
        bridge_res: ZeusProjectDelegationResult,
    ) -> None:
        """Materialize an escalation produced asynchronously by a project Hermes lane."""
        delegation = self.store.find_delegation(delegation_id)
        if delegation is None:
            return
        raw_draft = (
            dict(bridge_res.escalation) if isinstance(bridge_res.escalation, Mapping) else {}
        )
        summary = (bridge_res.summary or bridge_res.assistant_reply or "").strip()[:400]
        if not raw_draft.get("question_summary"):
            raw_draft["question_summary"] = (
                bridge_res.assistant_reply.strip()
                or summary
                or f"Project '{project.slug}' ({delegation.delegation_id}) requires ruling."
            )
        raw_draft.setdefault("hermes_thread_id", bridge_res.hermes_thread_id)
        if not raw_draft.get("run_id") and bridge_res.dispatched_run_ids:
            raw_draft["run_id"] = bridge_res.dispatched_run_ids[0]
        existing_tracked = [
            esc
            for esc in self.store.list_escalations(delegation_id=delegation_id)
            if esc.status != "superseded"
        ]
        draft_run_id = str(raw_draft.get("run_id") or "").strip() or None
        draft_artifact_hash = str(raw_draft.get("artifact_hash") or "").strip()
        draft_question = str(raw_draft.get("question_summary") or "").strip()
        if draft_run_id is not None:
            if any(
                esc.run_id == draft_run_id
                and str(esc.artifact_hash or "").strip() == draft_artifact_hash
                for esc in existing_tracked
            ):
                return
        elif any(
            esc.status in ("open", "awaiting_user")
            and esc.question_summary.strip() == draft_question
            for esc in existing_tracked
        ):
            return
        next_round = max((esc.round_index for esc in existing_tracked), default=-1) + 1
        self._materialize_escalation_packet(
            delegation=delegation,
            zeus_thread_id=delegation.zeus_thread_id,
            draft=raw_draft,
            round_index=next_round,
        )

    @staticmethod
    def _format_fenced_escalation_for_zeus(packet: EscalationPacket) -> dict[str, Any]:
        """Serialize an escalation packet with upstream prose wrapped in untrusted_data fences."""
        fenced_payload: dict[str, Any] = {
            "question_summary": packet.question_summary,
            "recommended_option_id": packet.recommended_option_id,
            "hermes_evidence": packet.hermes_evidence,
            "known_limitations": packet.known_limitations,
            "residual_risk": packet.residual_risk,
            "options": [opt.model_dump(mode="json") for opt in packet.options],
        }
        if packet.raw_error:
            fenced_payload["raw_error"] = packet.raw_error[:2000]
        return {
            "escalation_id": packet.escalation_id,
            "delegation_id": packet.delegation_id,
            "project_id": packet.project_id,
            "hermes_thread_id": packet.hermes_thread_id,
            "run_id": packet.run_id,
            "gate": packet.gate,
            "artifact_hash": packet.artifact_hash,
            "pause_kind": packet.pause_kind,
            "category": packet.category,
            "risk_tier": packet.risk_tier,
            "scope": packet.scope,
            "status": packet.status,
            "round_index": packet.round_index,
            "fenced_payload": fence_untrusted_data(
                f"hermes_escalation:{packet.escalation_id}",
                json.dumps(fenced_payload, ensure_ascii=False),
            ),
        }

    def _materialize_escalation_packet(
        self,
        *,
        delegation: DelegationRecord,
        zeus_thread_id: str,
        draft: Mapping[str, Any],
        round_index: int = 0,
    ) -> EscalationPacket:
        """Deterministically classify, fence, and persist an escalation packet in global.db."""
        question = str(draft.get("question_summary") or "").strip() or (
            f"Delegation {delegation.delegation_id} paused awaiting decision."
        )
        pause_kind = str(draft.get("pause_kind") or "clarify")
        gate = str(draft["gate"]) if draft.get("gate") else None
        run_id = str(draft["run_id"]) if draft.get("run_id") else None
        raw_cat = draft.get("category")
        raw_risk = draft.get("risk_tier")
        valid_cats: set[str] = {
            "decision",
            "clarification",
            "approval",
            "blocked",
            "failed",
            "infra_error",
            "gate_timeout",
            "emergency",
        }
        valid_risks: set[str] = {"low", "medium", "high"}
        explicit_cat = cast(EscalationCategory, raw_cat) if raw_cat in valid_cats else None
        explicit_risk = cast(EscalationRiskTier, raw_risk) if raw_risk in valid_risks else None

        raw_opts = draft.get("options")
        candidate_options = list(raw_opts) if isinstance(raw_opts, list) else []
        candidate_rec = (
            str(draft["recommended_option_id"]).strip()
            if draft.get("recommended_option_id")
            else None
        )
        sanitized = sanitize_escalation_summary_and_options(
            candidate_summary=question,
            candidate_options=candidate_options,
            candidate_recommended_option_id=candidate_rec,
            deterministic_raw_error=str(draft.get("raw_error") or ""),
            pause_kind=pause_kind,
            gate=gate,
            run_id=run_id,
            allow_raw_error_from_summary=bool(run_id or pause_kind == "blocked"),
        )
        options = list(sanitized.options)
        category, risk_tier = classify_escalation_risk_and_category(
            pause_kind=pause_kind,
            gate=gate,
            question_summary=sanitized.question_summary,
            raw_error=sanitized.raw_error,
            explicit_category=explicit_cat,
            explicit_risk_tier=explicit_risk,
        )

        artifact_hash = str(draft.get("artifact_hash") or "").strip()
        if not artifact_hash:
            run_part = run_id or ""
            hash_src = (
                f"{delegation.delegation_id}:{run_part}:{gate or ''}:"
                f"{sanitized.raw_error or sanitized.question_summary}"
            ).encode()
            artifact_hash = hashlib.sha256(hash_src).hexdigest()[:16]

        raw_spec_preview = draft.get("spec_preview")
        spec_preview: FourAgentSpecPreview | None = None
        if isinstance(raw_spec_preview, FourAgentSpecPreview):
            spec_preview = raw_spec_preview
        elif isinstance(raw_spec_preview, Mapping):
            with contextlib.suppress(ValueError):
                spec_preview = FourAgentSpecPreview.model_validate(raw_spec_preview)

        force_user = pause_kind in {
            FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
            "verification_stop_loss",
        } or (
            category != "infra_error"
            and (
                category == "emergency"
                or risk_tier == "high"
                or round_index >= MAX_ESCALATION_ROUNDS
            )
        )
        evidence_limit = 8 if pause_kind == "verification_stop_loss" else 5
        merged_evidence = list(
            dict.fromkeys(
                [
                    *[
                        str(x).strip()
                        for x in (draft.get("hermes_evidence") or [])
                        if str(x).strip()
                    ],
                    *sanitized.evidence_highlights,
                ]
            )
        )[:evidence_limit]
        packet = EscalationPacket(
            delegation_id=delegation.delegation_id,
            zeus_thread_id=zeus_thread_id,
            project_id=delegation.project_id,
            hermes_thread_id=(
                str(draft["hermes_thread_id"])
                if draft.get("hermes_thread_id")
                else delegation.target_hermes_thread_id
            ),
            run_id=run_id,
            gate=gate,
            artifact_hash=artifact_hash,
            pause_kind=pause_kind,
            category=category,
            risk_tier=risk_tier,
            scope="user_inbox" if force_user else "zeus_internal",
            status="awaiting_user" if force_user else "open",
            round_index=round_index,
            question_summary=sanitized.question_summary,
            raw_error=sanitized.raw_error,
            recommended_option_id=sanitized.recommended_option_id,
            options=options,
            spec_preview=spec_preview,
            hermes_evidence=merged_evidence,
            known_limitations=[
                str(x).strip()
                for x in (draft.get("known_limitations") or [])
                if str(x).strip()
            ][:4],
            residual_risk=str(draft.get("residual_risk") or ""),
        )
        return self.store.create_escalation(packet)

    def _push_ruling_downward(
        self,
        *,
        packet: EscalationPacket,
        ruling: EscalationRuling,
        zeus_thread_id: str,
    ) -> dict[str, Any]:
        """Push a resolved ruling through escalation_resume_bridge with hash fencing."""
        if not packet.project_id:
            fenced = self.store.mark_escalation_applied(
                packet.escalation_id,
                status="fenced",
                ruling_payload_patch={"resume_outcome": "fenced", "reason": "missing_project_id"},
            )
            return {
                "ok": False,
                "fenced": True,
                "escalation": fenced.model_dump(mode="json"),
                "summary": f"Escalation {packet.escalation_id} has no bound project (fenced).",
            }
        project = self.store.get_project(packet.project_id)
        with active_delegation_scope(packet.delegation_id):
            resume_res = self.escalation_resume_bridge(project, packet, ruling)
        if resume_res.outcome == "fenced":
            fenced = self.store.mark_escalation_applied(
                packet.escalation_id,
                status="fenced",
                ruling_payload_patch={
                    "resume_outcome": "fenced",
                    "resume_summary": resume_res.summary,
                },
            )
            return {
                "ok": False,
                "fenced": True,
                "escalation": fenced.model_dump(mode="json"),
                "summary": resume_res.summary or f"Escalation {packet.escalation_id} fenced.",
            }

        applied_patch: dict[str, Any] = {
            "resume_outcome": "applied",
            "resume_status": resume_res.status,
            "resume_summary": resume_res.summary,
        }
        if resume_res.handoff_status is not None:
            applied_patch["handoff_status"] = resume_res.handoff_status
        elif (
            packet.pause_kind == FOUR_AGENT_SPEC_RULING_PAUSE_KIND
            and resume_res.status == "failed"
        ):
            applied_patch["handoff_status"] = "failed"

        applied = self.store.mark_escalation_applied(
            packet.escalation_id,
            status="applied",
            ruling_payload_patch=applied_patch,
        )
        delegation = self.store.get_delegation(packet.delegation_id)
        merged_runs = list(
            dict.fromkeys([*delegation.dispatched_run_ids, *resume_res.dispatched_run_ids])
        )
        updated_delegation = self.store.update_delegation(
            delegation.delegation_id,
            status=resume_res.status,
            dispatched_run_ids=merged_runs,
            summary=resume_res.summary or delegation.summary,
        )

        next_packet: EscalationPacket | None = None
        if resume_res.next_escalation is not None:
            next_packet = self._materialize_escalation_packet(
                delegation=updated_delegation,
                zeus_thread_id=zeus_thread_id,
                draft=resume_res.next_escalation,
                round_index=packet.round_index + 1,
            )

        if (
            updated_delegation.status in ("completed", "failed")
            and resume_res.next_escalation is None
            and next_packet is None
        ):
            on_completion = getattr(self, "_on_delegation_completion", None)
            if callable(on_completion):
                reply_text = (resume_res.summary or updated_delegation.summary or "").strip()
                completion_event = AsyncDelegationCompletionEvent(
                    project=project,
                    delegation_id=updated_delegation.delegation_id,
                    zeus_thread_id=zeus_thread_id or updated_delegation.zeus_thread_id,
                    status=(
                        "completed" if updated_delegation.status == "completed" else "failed"
                    ),
                    objective=updated_delegation.objective,
                    assistant_reply=reply_text,
                    summary=(updated_delegation.summary or reply_text)[:400],
                    hermes_thread_id=updated_delegation.target_hermes_thread_id,
                    merged_run_ids=tuple(updated_delegation.dispatched_run_ids),
                )
                try:
                    on_completion(completion_event)
                except Exception as exc:  # noqa: BLE001 - never fail ruling on callback error
                    logger.exception(
                        "Failed to run completion callback after ruling resume for "
                        "delegation %s (%s): %s",
                        updated_delegation.delegation_id,
                        project.slug,
                        exc,
                    )

        payload: dict[str, Any] = {
            "ok": True,
            "fenced": False,
            "escalation": applied.model_dump(mode="json"),
            "delegation": updated_delegation.model_dump(mode="json"),
            "summary": (
                f"Applied {ruling.action} on {packet.escalation_id}; "
                f"delegation={updated_delegation.status}"
            ),
        }
        if next_packet is not None:
            payload["next_escalation"] = self._format_fenced_escalation_for_zeus(next_packet)
            if next_packet.status == "awaiting_user":
                payload["user_card"] = format_symmetric_user_card(next_packet)
        return payload

    def apply_zeus_escalation_ruling(
        self,
        ruling: EscalationRuling,
        *,
        zeus_thread_id: str | None = None,
    ) -> dict[str, Any]:
        """Deterministically validate and apply a Zeus ruling on an escalation ticket."""
        existing_by_req = self.store.find_escalation_by_request_id(ruling.ruling_request_id)
        if existing_by_req is not None:
            if existing_by_req.escalation_id != ruling.escalation_id:
                raise EscalationConflictError(
                    f"ruling_request_id {ruling.ruling_request_id!r} belongs to "
                    f"{existing_by_req.escalation_id!r}"
                )
            return {
                "ok": True,
                "idempotent_replay": True,
                "escalation": existing_by_req.model_dump(mode="json"),
                "summary": (
                    f"Idempotent replay for {existing_by_req.escalation_id} "
                    f"({existing_by_req.status})."
                ),
            }

        packet = self.store.get_escalation(ruling.escalation_id)
        if packet.status in ("applied", "fenced", "superseded"):
            return {
                "ok": False,
                "error": (
                    f"Escalation {packet.escalation_id} is already terminal "
                    f"(status={packet.status})."
                ),
                "escalation": packet.model_dump(mode="json"),
            }
        thread_id = zeus_thread_id or packet.zeus_thread_id

        if ruling.action == "auto_resolve":
            allowed, reject_reason = check_auto_resolve_allowed(packet, ruling.grounding_refs)
            if not allowed:
                if reject_reason == "awaiting_user_locked":
                    return {
                        "ok": False,
                        "reason": reject_reason,
                        "escalation": packet.model_dump(mode="json"),
                        "user_card": format_symmetric_user_card(packet),
                        "error": (
                            f"Escalation {packet.escalation_id} is locked in user_inbox "
                            "(awaiting_user); only explicit User resolution is permitted."
                        ),
                    }
                if reject_reason in ("missing_grounding_refs", "invalid_grounding_refs"):
                    bad_refs = [
                        r.strip()
                        for r in ruling.grounding_refs
                        if r.strip() and not is_valid_grounding_ref(r)
                    ]
                    return {
                        "ok": False,
                        "reason": reject_reason,
                        "invalid_refs": bad_refs,
                        "error": (
                            f"auto_resolve rejected ({reject_reason}): bad_refs={bad_refs!r}. "
                            "Each item in grounding_refs MUST be a bare token with NO prose "
                            "or spaces: 'profile.md', 'profile.md#section', 'handoff.md', "
                            "'projects/<slug>.md', 'lesson:L-YYYYMMDD-<slug>', 'zmsg-<id>', "
                            "or 'user_message:<id>'; otherwise call action='escalate_user'."
                        ),
                    }
                enforced, _ = self.store.record_escalation_ruling(
                    packet.escalation_id,
                    status="awaiting_user",
                    scope="user_inbox",
                    resolution_source=None,
                    ruling_request_id=ruling.ruling_request_id,
                    grounding_refs=ruling.grounding_refs,
                    ruling_payload={
                        "attempted_action": "auto_resolve",
                        "enforced_action": "escalate_user",
                        "reason": reject_reason,
                    },
                    options=ruling.symmetric_options or None,
                    profile_rule_suggestion=ruling.profile_rule_suggestion,
                )
                return {
                    "ok": False,
                    "enforced_action": "escalate_user",
                    "reason": reject_reason,
                    "escalation": enforced.model_dump(mode="json"),
                    "user_card": format_symmetric_user_card(enforced),
                    "error": (
                        f"Deterministic redline blocked auto_resolve ({reject_reason}); "
                        "moved escalation to user_inbox."
                    ),
                }
            # Verify cited Nyx lessons (both `lesson:L-...` and `[context/]lessons/L-*.md`)
            # exist, are active, and stay strictly within (target_project_slug, global) scope.
            # Also verify `projects/<slug>.md` refs do not cross project boundaries.
            target_project_slug: str | None = None
            if packet.project_id:
                bound_proj = self.store.find_project(packet.project_id)
                if bound_proj is not None:
                    target_project_slug = bound_proj.slug

            missing_lessons: list[str] = []
            retired_lessons: list[str] = []
            cross_project_refs: list[str] = []
            for raw_ref in ruling.grounding_refs:
                ref = raw_ref.strip()
                base_ref = ref.split("#", 1)[0]
                if base_ref.startswith(("projects/", "context/projects/")) and base_ref.endswith(
                    ".md"
                ):
                    cited_slug = base_ref.rsplit("/", 1)[-1].removesuffix(".md")
                    if target_project_slug is None or cited_slug != target_project_slug:
                        cross_project_refs.append(ref)
                    continue

                lesson_id: str | None = None
                if base_ref.startswith("lesson:"):
                    lesson_id = base_ref.removeprefix("lesson:")
                elif base_ref.startswith(("lessons/", "context/lessons/")) and base_ref.endswith(
                    ".md"
                ):
                    lesson_id = base_ref.rsplit("/", 1)[-1].removesuffix(".md")
                if lesson_id is None:
                    continue

                try:
                    lesson_rec = self.memory_vault.get_lesson(lesson_id)
                except NyxMemoryError:
                    lesson_rec = None
                if lesson_rec is None:
                    missing_lessons.append(ref)
                elif lesson_rec.scope == "project" and (
                    target_project_slug is None or lesson_rec.project_slug != target_project_slug
                ):
                    cross_project_refs.append(ref)
                elif lesson_rec.status != "active":
                    retired_lessons.append(ref)

            if cross_project_refs or retired_lessons or missing_lessons:
                if cross_project_refs:
                    reason_code = "cross_project_grounding_ref"
                elif retired_lessons:
                    reason_code = "retired_lesson_ref"
                else:
                    reason_code = "missing_lesson_ref"
                scoped_active = (
                    self.memory_vault.list_lessons(
                        status="active",
                        project_slug=target_project_slug,
                        include_global=True,
                    )
                    if target_project_slug is not None
                    else self.memory_vault.list_lessons(status="active", global_only=True)
                )
                active_ids = [f"lesson:{item.lesson_id}" for item in scoped_active[:5]]
                return {
                    "ok": False,
                    "reason": reason_code,
                    "cross_project_refs": cross_project_refs,
                    "retired_refs": retired_lessons,
                    "missing_refs": missing_lessons,
                    "active_lesson_refs": active_ids,
                    "error": (
                        f"auto_resolve rejected ({reason_code}): "
                        f"cross_project={cross_project_refs!r}, retired={retired_lessons!r}, "
                        f"missing={missing_lessons!r}. Only in-scope ACTIVE lessons or project "
                        f"context may ground rulings; in-scope active lessons: {active_ids!r}. "
                        "Cite a valid in-scope ref or call action='escalate_user'."
                    ),
                }
            if (
                not ruling.ruling_message
                and not ruling.selected_option_id
                and ruling.approve_gate is not True
            ):
                return {
                    "ok": False,
                    "error": (
                        "auto_resolve requires ruling_message, selected_option_id, "
                        "or approve_gate=true."
                    ),
                }
            recorded, replayed = self.store.record_escalation_ruling(
                packet.escalation_id,
                status="zeus_resolved",
                scope="zeus_internal",
                resolution_source="zeus_auto",
                ruling_request_id=ruling.ruling_request_id,
                grounding_refs=ruling.grounding_refs,
                ruling_payload={
                    "action": "auto_resolve",
                    "ruling_message": ruling.ruling_message,
                    "selected_option_id": ruling.selected_option_id,
                    "approve_gate": ruling.approve_gate,
                },
                profile_rule_suggestion=ruling.profile_rule_suggestion,
            )
            if replayed:
                return {
                    "ok": True,
                    "idempotent_replay": True,
                    "escalation": recorded.model_dump(mode="json"),
                    "summary": f"Idempotent replay for {recorded.escalation_id}.",
                }
            return self._push_ruling_downward(
                packet=recorded,
                ruling=ruling,
                zeus_thread_id=thread_id,
            )

        if ruling.action == "bounce_hermes":
            allowed, reject_reason = check_bounce_allowed(packet)
            if not allowed:
                if reject_reason == "awaiting_user_locked":
                    return {
                        "ok": False,
                        "reason": reject_reason,
                        "escalation": packet.model_dump(mode="json"),
                        "user_card": format_symmetric_user_card(packet),
                        "error": (
                            f"Escalation {packet.escalation_id} is locked in user_inbox "
                            "(awaiting_user); cannot bounce back to Hermes."
                        ),
                    }
                enforced, _ = self.store.record_escalation_ruling(
                    packet.escalation_id,
                    status="awaiting_user",
                    scope="user_inbox",
                    resolution_source=None,
                    ruling_request_id=ruling.ruling_request_id,
                    ruling_payload={
                        "attempted_action": "bounce_hermes",
                        "enforced_action": "escalate_user",
                        "reason": reject_reason,
                    },
                )
                return {
                    "ok": False,
                    "enforced_action": "escalate_user",
                    "reason": reject_reason,
                    "escalation": enforced.model_dump(mode="json"),
                    "user_card": format_symmetric_user_card(enforced),
                    "error": (
                        f"Deterministic guard blocked bounce_hermes ({reject_reason}); "
                        "moved escalation to user_inbox."
                    ),
                }
            if not ruling.ruling_message:
                return {
                    "ok": False,
                    "error": (
                        "bounce_hermes requires a concrete repo-check question "
                        "in ruling_message."
                    ),
                }
            bounced, replayed = self.store.record_escalation_ruling(
                packet.escalation_id,
                status="bounced_hermes",
                scope="zeus_internal",
                resolution_source=None,
                ruling_request_id=ruling.ruling_request_id,
                grounding_refs=ruling.grounding_refs,
                ruling_payload={
                    "action": "bounce_hermes",
                    "ruling_message": ruling.ruling_message,
                },
                increment_round=False,
            )
            if replayed:
                return {
                    "ok": True,
                    "idempotent_replay": True,
                    "escalation": bounced.model_dump(mode="json"),
                    "summary": f"Idempotent replay for {bounced.escalation_id}.",
                }
            return self._push_ruling_downward(
                packet=bounced,
                ruling=ruling,
                zeus_thread_id=thread_id,
            )

        # action == "escalate_user"
        if (
            packet.pause_kind in LOCKED_ESCALATION_REFRAME_PAUSE_KINDS
            and packet.status == "awaiting_user"
        ):
            lock_reason = (
                "four_agent_spec_ruling_locked"
                if packet.pause_kind == FOUR_AGENT_SPEC_RULING_PAUSE_KIND
                else "host_exec_approval_locked"
            )
            return {
                "ok": False,
                "reason": lock_reason,
                "escalation": packet.model_dump(mode="json"),
                "user_card": format_symmetric_user_card(packet),
                "error": (
                    f"Escalation {packet.escalation_id} is a hash-locked {packet.pause_kind} "
                    "approval card; its headline and options cannot be overwritten in place."
                ),
            }

        was_awaiting_user = packet.status == "awaiting_user"
        prev_revision_count = int(packet.ruling_payload.get("revision_count") or 0)
        candidate_headline = (
            (ruling.question_summary or "").strip() or ruling.ruling_message.strip()
        )
        sanitized_headline = (
            sanitize_reframed_question_summary(candidate_headline)
            if candidate_headline
            else None
        )
        headline_rejected = bool(candidate_headline) and sanitized_headline is None
        if was_awaiting_user and headline_rejected and not ruling.symmetric_options:
            return {
                "ok": False,
                "reason": "invalid_reframed_summary",
                "escalation": packet.model_dump(mode="json"),
                "user_card": format_symmetric_user_card(packet),
                "error": (
                    "Reframed headline rejected: contains stack trace, raw error dump, or "
                    "absolute file path. Re-call resolve_escalation(action='escalate_user') "
                    "with a new ruling_request_id and a concise plain-language headline "
                    "(<= 260 chars, no file paths or stack traces)."
                ),
            }

        ruling_payload: dict[str, Any] = {"action": "escalate_user"}
        if sanitized_headline is not None:
            ruling_payload["framing_summary"] = sanitized_headline
        elif headline_rejected:
            ruling_payload["summary_sanitization_rejected"] = True

        escalated, replayed = self.store.record_escalation_ruling(
            packet.escalation_id,
            status="awaiting_user",
            scope="user_inbox",
            resolution_source=None,
            ruling_request_id=ruling.ruling_request_id,
            grounding_refs=ruling.grounding_refs,
            ruling_payload=ruling_payload,
            question_summary=sanitized_headline,
            options=ruling.symmetric_options or None,
            recommended_option_id=ruling.recommended_option_id,
            profile_rule_suggestion=ruling.profile_rule_suggestion,
        )
        revision_count = int(escalated.ruling_payload.get("revision_count") or 0)
        did_refresh = was_awaiting_user and not replayed and revision_count > prev_revision_count
        if did_refresh and headline_rejected:
            summary_msg = (
                f"Refreshed options on {escalated.escalation_id} in user_inbox "
                f"(revision {revision_count}); headline update was rejected by sanitization "
                "and kept unchanged."
            )
        elif did_refresh:
            summary_msg = (
                f"Refreshed {escalated.escalation_id} in user_inbox (revision {revision_count})."
            )
        elif was_awaiting_user and not replayed:
            summary_msg = (
                f"Escalation {escalated.escalation_id} remained unchanged in user_inbox."
            )
        else:
            summary_msg = f"Escalated {escalated.escalation_id} to user_inbox."
        return {
            "ok": True,
            "idempotent_replay": replayed,
            "escalation": escalated.model_dump(mode="json"),
            "user_card": format_symmetric_user_card(escalated),
            "summary": summary_msg,
        }

    def resolve_user_escalation(
        self,
        escalation_id: str,
        *,
        ruling_message: str = "",
        ruling_request_id: str | None = None,
        selected_option_id: str | None = None,
        approve_gate: bool | None = None,
        fork_rulings: dict[str, str] | None = None,
        post_approve_action: PostApproveAction | None = None,
        accept_risk: bool = False,
        risk_reason: str = "",
        persist_profile_rule: str | None = None,
        apply_suggested_rule: bool = False,
        on_state_changed: Callable[[], None] | None = None,
        locale: str | None = None,
    ) -> dict[str, Any]:
        """Apply a User ruling to an awaiting_user escalation and optionally update profile.md."""
        req_id = (ruling_request_id or "").strip() or new_id("ureq")
        existing_by_req = self.store.find_escalation_by_request_id(req_id)
        if existing_by_req is not None:
            if existing_by_req.escalation_id != escalation_id:
                raise EscalationConflictError(
                    f"ruling_request_id {req_id!r} belongs to {existing_by_req.escalation_id!r}"
                )
            return {
                "ok": True,
                "idempotent_replay": True,
                "escalation": existing_by_req.model_dump(mode="json"),
                "summary": (
                    f"Idempotent replay for user ruling on {existing_by_req.escalation_id}."
                ),
            }

        packet = self.store.get_escalation(escalation_id)
        explicit_locale = normalize_locale(locale)
        if explicit_locale is not None and packet.zeus_thread_id:
            with contextlib.suppress(Exception):
                self.store.update_zeus_thread_locale(packet.zeus_thread_id, explicit_locale)
        if packet.status in ("applied", "fenced", "superseded"):
            return {
                "ok": False,
                "error": (
                    f"Escalation {packet.escalation_id} is already terminal "
                    f"(status={packet.status})."
                ),
                "escalation": packet.model_dump(mode="json"),
            }
        clean_msg = ruling_message.strip()
        clean_forks = {
            str(k).strip(): str(v).strip()
            for k, v in (fork_rulings or {}).items()
            if str(k).strip() and str(v).strip()
        }
        clean_risk_reason = risk_reason.strip()
        if (
            not clean_msg
            and not selected_option_id
            and approve_gate is not True
            and not clean_forks
            and post_approve_action is None
            and not accept_risk
        ):
            raise ValueError(
                "User escalation ruling requires ruling_message, selected_option_id, "
                "approve_gate=True, fork_rulings, post_approve_action, or accept_risk=True"
            )

        ruling = EscalationRuling(
            escalation_id=escalation_id,
            action="auto_resolve",
            ruling_request_id=req_id,
            ruling_message=clean_msg,
            selected_option_id=selected_option_id,
            approve_gate=approve_gate,
            grounding_refs=["user_direct_ruling"],
            fork_rulings=clean_forks,
            post_approve_action=post_approve_action,
            accept_risk=accept_risk,
            risk_reason=clean_risk_reason,
        )
        ruling_payload: dict[str, Any] = {
            "ruling_message": clean_msg,
            "selected_option_id": selected_option_id,
            "approve_gate": approve_gate,
        }
        if clean_forks:
            ruling_payload["fork_rulings"] = clean_forks
        if post_approve_action is not None:
            ruling_payload["post_approve_action"] = post_approve_action
        if accept_risk:
            ruling_payload["accept_risk"] = True
            if clean_risk_reason:
                ruling_payload["risk_reason"] = clean_risk_reason
        recorded, replayed = self.store.record_escalation_ruling(
            packet.escalation_id,
            status="user_resolved",
            scope="user_inbox",
            resolution_source="user",
            ruling_request_id=req_id,
            grounding_refs=["user_direct_ruling"],
            ruling_payload=ruling_payload,
        )
        if replayed:
            return {
                "ok": True,
                "idempotent_replay": True,
                "escalation": recorded.model_dump(mode="json"),
                "summary": f"Idempotent replay for {recorded.escalation_id}.",
            }

        if recorded.pause_kind == HOST_EXEC_APPROVAL_PAUSE_KIND:
            if selected_option_id == "reject" or approve_gate is False:
                approved = False
            elif selected_option_id == "approve" or approve_gate is True:
                approved = True
            else:
                approved = False
            woken = self.approval_broker.resolve(
                recorded.escalation_id,
                approved=approved,
                ruling_message=clean_msg,
            )
            if not woken:
                fenced = self.store.mark_escalation_applied(
                    recorded.escalation_id,
                    status="fenced",
                    ruling_payload_patch={
                        "resume_outcome": "fenced",
                        "reason": "approval_waiter_expired",
                        "approved": approved,
                    },
                )
                return {
                    "ok": False,
                    "fenced": True,
                    "approved": False,
                    "escalation": fenced.model_dump(mode="json"),
                    "summary": (
                        f"Host confirmation {recorded.escalation_id} expired or "
                        "server restarted before approval (fenced)."
                    ),
                }
            applied = self.store.mark_escalation_applied(
                recorded.escalation_id,
                status="applied",
                ruling_payload_patch={
                    "resume_outcome": "applied",
                    "approved": approved,
                },
            )
            res: dict[str, Any] = {
                "ok": True,
                "fenced": False,
                "approved": approved,
                "escalation": applied.model_dump(mode="json"),
                "summary": (
                    f"Host confirmation {recorded.escalation_id} "
                    f"{'approved' if approved else 'rejected'}."
                ),
            }
        else:
            prev_delegation_status: DelegationStatus | None = None
            prev_delegation_summary: str | None = None
            marked_running = False
            if recorded.delegation_id:
                with contextlib.suppress(Exception):
                    cur_del = self.store.get_delegation(recorded.delegation_id)
                    if cur_del.status not in ("completed", "cancelled"):
                        prev_delegation_status = cur_del.status
                        prev_delegation_summary = cur_del.summary
                        in_flight_summary = _build_in_flight_ruling_summary(
                            recorded,
                            post_approve_action=post_approve_action,
                            selected_option_id=selected_option_id,
                            approve_gate=approve_gate,
                        )
                        self.store.update_delegation(
                            recorded.delegation_id,
                            status="running",
                            summary=in_flight_summary,
                        )
                        marked_running = True
            if on_state_changed is not None:
                with contextlib.suppress(Exception):
                    on_state_changed()
            try:
                res = self._push_ruling_downward(
                    packet=recorded,
                    ruling=ruling,
                    zeus_thread_id=recorded.zeus_thread_id,
                )
            except Exception as exc:
                with contextlib.suppress(Exception):
                    self.store.record_escalation_ruling(
                        recorded.escalation_id,
                        status="awaiting_user",
                        scope="user_inbox",
                        ruling_payload={
                            "resume_error": str(exc)[:400],
                            "failed_ruling_request_id": req_id,
                        },
                    )
                if marked_running and prev_delegation_status is not None:
                    with contextlib.suppress(Exception):
                        self.store.update_delegation(
                            recorded.delegation_id,
                            status=prev_delegation_status,
                            summary=prev_delegation_summary or "",
                        )
                if on_state_changed is not None:
                    with contextlib.suppress(Exception):
                        on_state_changed()
                raise
            if (
                (res.get("fenced") or not res.get("ok"))
                and marked_running
                and prev_delegation_status is not None
            ):
                with contextlib.suppress(Exception):
                    self.store.update_delegation(
                        recorded.delegation_id,
                        status=prev_delegation_status,
                        summary=prev_delegation_summary or "",
                    )
            if on_state_changed is not None:
                with contextlib.suppress(Exception):
                    on_state_changed()
        rule_text = (persist_profile_rule or "").strip()
        if not rule_text and apply_suggested_rule and recorded.profile_rule_suggestion:
            rule_text = recorded.profile_rule_suggestion.strip()
        if rule_text and res.get("ok"):
            profile_path = self.context_store.write_profile(
                f"- {rule_text}" if not rule_text.startswith("-") else rule_text,
                mode="append",
            )
            res["persisted_profile_rule"] = rule_text
            res["profile_path"] = str(profile_path)
        return res

    def list_user_inbox(
        self,
        *,
        thread_id: str | None = None,
        stale_only: bool = False,
    ) -> list[EscalationPacket]:
        """Return only user-facing escalations (never internal Zeus-resolved tickets)."""
        return self.store.list_escalations(
            zeus_thread_id=thread_id,
            scope="user_inbox",
            status="awaiting_user",
            stale_only=stale_only,
        )

    def list_zeus_digest(
        self,
        *,
        thread_id: str | None = None,
    ) -> list[EscalationPacket]:
        """Return passive audit digest of internal escalations handled by Zeus."""
        return self.store.list_escalations(
            zeus_thread_id=thread_id,
            scope="zeus_internal",
            status=("zeus_resolved", "applied", "bounced_hermes"),
        )

    def record_ruling_override(
        self,
        escalation_id: str,
        *,
        reason: str,
        preferred_rule: str = "",
    ) -> tuple[ZeusRulingOverride, Path]:
        """Record a user override of a Zeus ruling so Nyx Dream traces and corrects its source."""
        packet = self.store.find_escalation(escalation_id)
        if packet is None:
            raise NyxMemoryError(f"Escalation {escalation_id!r} not found in GlobalStore.")
        project_slug: str | None = None
        if packet.project_id:
            project = self.store.find_project(packet.project_id)
            if project is not None:
                project_slug = project.slug
        original_ruling = str(
            packet.ruling_payload.get("ruling_message") or packet.question_summary
        ).strip()
        return self.memory_vault.record_ruling_override(
            escalation_id=packet.escalation_id,
            user_reason=reason,
            preferred_rule=preferred_rule,
            project_slug=project_slug,
            original_resolution_source=packet.resolution_source,
            original_ruling=original_ruling,
            original_grounding_refs=packet.grounding_refs,
        )

    def ack_escalation(self, escalation_id: str) -> EscalationPacket:
        """Acknowledge an open/awaiting escalation so stale checks do not re-escalate it."""
        return self.store.ack_escalation(escalation_id)

"""Default escalation resume bridge and approved-spec Hermes handoff for Global Zeus."""

from __future__ import annotations

import contextlib
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

from olympus.core.contracts import (
    ApprovalTarget,
    DelegationStatus,
    DeliberationSummary,
    GoalSpec,
    ProjectRecord,
    RunStatus,
)
from olympus.core.four_agent_bridge import (
    build_four_agent_spec_preview,
    build_handoff_idempotency_key,
    goal_spec_to_acceptance_spec,
)
from olympus.core.global_contracts import (
    FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
    EscalationPacket,
    EscalationRuling,
    PostApproveAction,
    SymmetricOption,
    build_effective_ruling_message,
    contains_forbidden_summary_artifacts,
)
from olympus.core.global_store import (
    GlobalStore,
    resolve_olympus_home,
)
from olympus.core.locale import normalize_locale
from olympus.core.store import NotFoundError, RunStore
from olympus.core.verification_contracts import AcceptanceSpec
from olympus.harness.holdout_vault import HoldoutVault
from olympus.providers.base import LLMProvider
from olympus.session.executor import RunExecutionManager
from olympus.session.hermes import (
    HermesConfig,
    HermesService,
    active_delegation_scope,
    extract_hermes_escalation_draft,
    resolve_hermes_context_snippets,
    resolve_hermes_memory_lessons,
    resolve_hermes_nyx_skills_dir,
    summarize_escalation_with_hermes,
)
from olympus.session.runner import (
    SessionConfig,
    SessionRunner,
    extract_run_pause_snapshot,
)
from olympus.session.stall_guard import (
    DEFAULT_SAFETY_MAX_STEPS,
)
from olympus.session.zeus_contracts import (
    EscalationResumeBridge,
    ZeusConfig,
    ZeusEscalationResumeResult,
    _build_align_nyx_metadata,
    _provider_session_overrides,
    _resolve_zeus_facade_callable,
    aggregate_delegation_status,
)


def _load_run_deliberation_summary(
    project_state_dir: Path,
    run_id: str,
) -> DeliberationSummary | None:
    """Load persisted Stage 1 deliberation-align.json for a completed or paused run."""
    for subdir in ("runs", "artifacts"):
        candidate = project_state_dir / subdir / run_id / "deliberation-align.json"
        if not candidate.is_file():
            continue
        try:
            return DeliberationSummary.model_validate_json(
                candidate.read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            return None
    return None


def _format_accepted_spec_handoff_message(
    *,
    handoff_key: str,
    source_run_id: str,
    source_goal_spec_hash: str,
    acceptance_spec_hash: str,
    spec_path: Path,
    goal_spec: GoalSpec,
    criteria_lines: Sequence[str],
    out_of_scope: Sequence[str],
) -> str:
    """Format the structured [ACCEPTED_SPEC_HANDOFF] wake-up message for project Hermes."""
    lines = [
        "[ACCEPTED_SPEC_HANDOFF]",
        f"handoff_key: {handoff_key}",
        f"source_run_id: {source_run_id}",
        f"source_goal_spec_hash: {source_goal_spec_hash}",
        f"acceptance_spec_hash: {acceptance_spec_hash}",
        f"spec_path: {spec_path}",
        "frozen_by: user",
        "",
        "## Approved Goal",
        goal_spec.goal.strip(),
        "",
        "## Acceptance Checklist",
        *(criteria_lines or ["- (See persisted AcceptanceSpec JSON at spec_path)"]),
    ]
    if out_of_scope:
        lines.extend(["", "## Out of Scope", *(f"- {item}" for item in out_of_scope)])
    lines.extend(
        [
            "",
            "## Execution Directive",
            "This AcceptanceSpec has already been aligned via Stage 1 four-agent deliberation "
            "and frozen by the user. Proceed directly with Worker Orchestration "
            "(`spawn_worker` with `acceptance_spec_hash` in isolated `worktree` sandboxes -> "
            "`promote_worker_changes` -> `run_local_fast_checks` -> "
            "`run_independent_verification` with 2-round stop-loss). "
            "Do NOT re-dispatch `spec_deliberate` or `full_sdlc_tdd`.",
        ]
    )
    return "\n".join(lines)


def _build_hermes_handoff_retry_escalation(
    *,
    run_id: str,
    goal_spec: GoalSpec,
    goal_spec_hash: str,
    acceptance_spec_hash: str,
    handoff_key: str,
    target_hermes_thread_id: str,
    error_summary: str,
    packet: EscalationPacket,
    delib_summary: DeliberationSummary | None = None,
) -> dict[str, Any]:
    """Build a reachable user-inbox retry escalation when Hermes wake-up fails after freezing."""
    clean_err = re.sub(r"\s+", " ", error_summary).strip()[:220]
    if packet.spec_preview is not None:
        preview_payload = packet.spec_preview.model_dump(mode="json")
    else:
        preview_payload = build_four_agent_spec_preview(
            run_id=run_id,
            goal_spec=goal_spec,
            deliberation_summary=delib_summary,
            can_handoff_to_hermes=True,
            handoff_blocked_reason="",
        ).model_dump(mode="json")
    # AcceptanceSpec is already frozen on a Hermes handoff retry; never carry
    # stale Stage-1 blocking decision_forks or blocked handoff flags into retry cards.
    preview_payload["decision_forks"] = []
    preview_payload["unresolved_blockers"] = []
    preview_payload["can_handoff_to_hermes"] = True
    preview_payload["handoff_blocked_reason"] = ""

    if clean_err and not contains_forbidden_summary_artifacts(clean_err):
        summary_line = (
            f"验货单已冻结（{acceptance_spec_hash[:19]}），但唤醒 Hermes 移交失败"
            f"（可重试）：{clean_err}"
        )
    else:
        summary_line = (
            f"验货单已冻结（{acceptance_spec_hash[:19]}），但唤醒 Hermes 移交失败（可重试）。"
            "请选择是否重新移交 Hermes 开始实现。"
        )

    retry_options = [
        SymmetricOption(
            option_id="handoff_hermes",
            label="重试移交 Hermes 开始实现",
            summary="复用已冻结的验货单，重新唤醒项目 Hermes 编排实现与独立验货",
            failure_cost="若 Hermes 或模型提供方故障尚未恢复，本次重试可能再次失败",
        ).model_dump(mode="json"),
        SymmetricOption(
            option_id="hold_for_now",
            label="暂缓移交，保留已冻结验货单",
            summary="保持当前验货单冻结状态，待排查故障后再手动继续",
            failure_cost="项目实现暂停，需后续重新触发交接",
            is_do_nothing_baseline=True,
        ).model_dump(mode="json"),
    ]
    return {
        "run_id": run_id,
        "pause_kind": FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
        "gate": "spec",
        "artifact_hash": goal_spec_hash,
        "hermes_thread_id": target_hermes_thread_id,
        "category": "failed",
        "risk_tier": "medium",
        "question_summary": summary_line[:800],
        "raw_error": error_summary[:1000],
        "recommended_option_id": "handoff_hermes",
        "options": retry_options,
        "spec_preview": preview_payload,
        "hermes_evidence": [
            f"handoff_key={handoff_key}",
            f"acceptance_spec_hash={acceptance_spec_hash}",
            f"handoff_error={clean_err[:160]}" if clean_err else "handoff_error=unknown",
        ],
    }


def _handoff_approved_spec_to_hermes(
    *,
    project: ProjectRecord,
    packet: EscalationPacket,
    run_store: RunStore,
    project_root: Path,
    project_state_dir: Path,
    provider: LLMProvider,
    config: ZeusConfig,
    locale: str | None = None,
) -> ZeusEscalationResumeResult:
    """Deterministically freeze AcceptanceSpec and idempotently wake project Hermes."""
    run_id = packet.run_id or ""
    if not run_id:
        return ZeusEscalationResumeResult(
            outcome="fenced",
            status="paused",
            summary="Cannot hand off to Hermes: missing source run_id.",
        )

    run_snap = run_store.get_run(run_id)
    final_spec: GoalSpec | None = run_snap.get("spec")
    if final_spec is None:
        return ZeusEscalationResumeResult(
            outcome="applied",
            status="failed",
            handoff_status="failed",
            summary=f"Run {run_id} completed without a GoalSpec; cannot hand off to Hermes.",
            dispatched_run_ids=[run_id],
        )

    goal_spec_hash = final_spec.content_hash
    handoff_key = build_handoff_idempotency_key(
        run_id=run_id,
        goal_spec_hash=goal_spec_hash,
    )

    existing_events = run_store.list_events(run_id)
    for ev in reversed(existing_events):
        if (
            ev.event_type == "handoff.hermes_dispatched"
            and ev.payload.get("handoff_key") == handoff_key
        ):
            prior_runs = [
                str(r)
                for r in (ev.payload.get("dispatched_run_ids") or ())
                if str(r).strip()
            ]
            prior_acc_hash = str(ev.payload.get("acceptance_spec_hash") or "")
            merged_runs = list(dict.fromkeys([run_id, *prior_runs]))
            return ZeusEscalationResumeResult(
                outcome="applied",
                status="dispatched" if prior_runs else "completed",
                handoff_status="dispatched",
                summary=(
                    f"Idempotent handoff replay ({handoff_key}): AcceptanceSpec "
                    f"{prior_acc_hash or 'frozen'} was already dispatched to Hermes."
                ),
                dispatched_run_ids=merged_runs,
            )

    vault = HoldoutVault(
        project_slug=project.slug,
        olympus_home=config.olympus_home,
    )
    delib_summary: DeliberationSummary | None = None
    acceptance_spec: AcceptanceSpec | None = None
    spec_path: Path | None = None
    for ev in reversed(existing_events):
        if (
            ev.event_type == "handoff.acceptance_spec_frozen"
            and ev.payload.get("handoff_key") == handoff_key
        ):
            frozen_hash = str(ev.payload.get("acceptance_spec_hash") or "").strip()
            if frozen_hash:
                loaded_spec = vault.load_acceptance_spec(frozen_hash)
                if loaded_spec is not None:
                    acceptance_spec = loaded_spec
                    raw_path = str(ev.payload.get("spec_path") or "").strip()
                    if raw_path and Path(raw_path).is_file():
                        spec_path = Path(raw_path)
                    else:
                        short_hash = loaded_spec.content_hash.split(":", 1)[-1][:12]
                        spec_path = vault.specs_dir / f"{short_hash}.json"
            break

    if acceptance_spec is None or spec_path is None:
        delib_summary = _load_run_deliberation_summary(project_state_dir, run_id)
        acceptance_spec = goal_spec_to_acceptance_spec(
            final_spec,
            project_slug=project.slug,
            deliberation_summary=delib_summary,
            source_run_id=run_id,
            frozen_by="user",
        )
        spec_path = vault.save_acceptance_spec(acceptance_spec)
        run_store.append_event(
            run_id=run_id,
            stage="handoff",
            event_type="handoff.acceptance_spec_frozen",
            actor="zeus",
            payload={
                "handoff_key": handoff_key,
                "acceptance_spec_hash": acceptance_spec.content_hash,
                "spec_path": str(spec_path),
                "source_goal_spec_hash": goal_spec_hash,
                "frozen_by": acceptance_spec.frozen_by,
            },
        )

    target_hermes_thread_id = packet.hermes_thread_id
    if not target_hermes_thread_id:
        target_hermes_thread_id = run_store.get_or_create_hermes_thread(
            workspace_root=project_root
        ).thread_id

    criteria_lines = [
        f"- [{crit.criterion_id}] {crit.title}: {crit.description}"
        for crit in acceptance_spec.criteria
    ]
    handoff_message = _format_accepted_spec_handoff_message(
        handoff_key=handoff_key,
        source_run_id=run_id,
        source_goal_spec_hash=goal_spec_hash,
        acceptance_spec_hash=acceptance_spec.content_hash,
        spec_path=spec_path,
        goal_spec=final_spec,
        criteria_lines=criteria_lines,
        out_of_scope=list(final_spec.out_of_scope),
    )

    global_ctx, project_ctx = resolve_hermes_context_snippets(
        project_root,
        olympus_home=config.olympus_home,
        profile_max_chars=config.profile_max_chars,
    )
    lessons_ctx = resolve_hermes_memory_lessons(
        project_root,
        query=final_spec.goal,
        olympus_home=config.olympus_home,
    )
    nyx_skills_dir = resolve_hermes_nyx_skills_dir(
        project_root,
        olympus_home=config.olympus_home,
    )
    wait = bool(config.wait)
    executor = RunExecutionManager(
        mode="thread" if wait else "subprocess",
        state_dir=project_state_dir,
    )
    norm_locale = normalize_locale(locale)
    dispatcher = None
    if not config.record_only:
        align_nyx_meta = dict(
            _build_align_nyx_metadata(
                config.olympus_home,
                project_slug=project.slug,
                query=final_spec.goal,
            )
            or {}
        )
        if norm_locale is not None:
            align_nyx_meta["locale"] = norm_locale
        base_session_cfg = SessionConfig(
            workspace_root=project_root,
            state_dir=project_state_dir,
            workspace_mode=project.default_workspace_mode,
            **_provider_session_overrides(provider),
            stage_driver=config.stage_driver,
            worker_driver=config.worker_driver,
            reviewer_driver=config.reviewer_driver,
            pi_provider=config.pi_provider,
            thinking_level=config.thinking_level,
            execution_drivers=config.execution_drivers,
            metadata=align_nyx_meta,
            locale=norm_locale,
            provider_builder=lambda **_kwargs: provider,
        )
        dispatcher = executor.as_dispatcher(
            base_config=base_session_cfg,
            hermes_thread_id=target_hermes_thread_id,
            wait=wait,
        )

    hermes = HermesService(
        store=run_store,
        provider=provider,
        config=HermesConfig(
            workspace_root=project_root,
            max_steps=DEFAULT_SAFETY_MAX_STEPS,
            default_workspace_mode=project.default_workspace_mode,
            stage_driver=config.stage_driver,
            worker_driver=config.worker_driver,
            reviewer_driver=config.reviewer_driver,
            pi_provider=config.pi_provider,
            thinking_level=config.thinking_level,
            fallback_driver=config.fallback_driver,
            fallback_model=config.fallback_model,
            execution_drivers=config.execution_drivers,
            global_context_snippet=global_ctx,
            project_context_snippet=project_ctx,
            memory_lessons_snippet=lessons_ctx,
            caller_mode="zeus_supervised",
            enable_worker_orchestration=not config.record_only,
            state_dir=project_state_dir,
            nyx_skills_dir=nyx_skills_dir,
            project_slug=project.slug,
            olympus_home=config.olympus_home,
            preturn_recall_config=config.preturn_recall_config,
        ),
        run_dispatcher=dispatcher,
        execution_tracker=executor,
    )
    try:
        with active_delegation_scope(packet.delegation_id):
            handoff_kwargs: dict[str, Any] = {"thread_id": target_hermes_thread_id}
            if norm_locale is not None:
                handoff_kwargs["locale"] = norm_locale
            turn, _ = hermes.send_message(handoff_message, **handoff_kwargs)
    except Exception as exc:  # noqa: BLE001 - preserve frozen spec and record retryable failure
        err_text = str(exc).strip() or type(exc).__name__
        run_store.append_event(
            run_id=run_id,
            stage="handoff",
            event_type="handoff.hermes_failed",
            actor="zeus",
            payload={
                "handoff_key": handoff_key,
                "acceptance_spec_hash": acceptance_spec.content_hash,
                "spec_path": str(spec_path),
                "source_goal_spec_hash": goal_spec_hash,
                "hermes_thread_id": target_hermes_thread_id,
                "error": err_text[:400],
            },
        )
        retry_esc = _build_hermes_handoff_retry_escalation(
            run_id=run_id,
            goal_spec=final_spec,
            goal_spec_hash=goal_spec_hash,
            acceptance_spec_hash=acceptance_spec.content_hash,
            handoff_key=handoff_key,
            target_hermes_thread_id=target_hermes_thread_id,
            error_summary=err_text,
            packet=packet,
            delib_summary=delib_summary,
        )
        return ZeusEscalationResumeResult(
            outcome="applied",
            status="failed",
            handoff_status="failed",
            summary=(
                f"AcceptanceSpec frozen ({acceptance_spec.content_hash}, "
                f"handoff_key={handoff_key}), but Hermes handoff failed (retryable): {err_text}"
            )[:400],
            dispatched_run_ids=[run_id],
            next_escalation=retry_esc,
        )
    finally:
        hermes.close()
        executor.shutdown(wait=wait)

    if turn.stop_reason.startswith("provider_error"):
        stop_err = turn.stop_reason.strip()[:300]
        assistant_content = turn.assistant_message.content.strip()
        stop_err_head = stop_err[:80]
        if assistant_content and stop_err_head and stop_err_head in assistant_content[:300]:
            err_msg = assistant_content[:300]
        else:
            err_msg = stop_err or assistant_content[:300]
        run_store.append_event(
            run_id=run_id,
            stage="handoff",
            event_type="handoff.hermes_failed",
            actor="zeus",
            payload={
                "handoff_key": handoff_key,
                "acceptance_spec_hash": acceptance_spec.content_hash,
                "spec_path": str(spec_path),
                "source_goal_spec_hash": goal_spec_hash,
                "hermes_thread_id": target_hermes_thread_id,
                "error": err_msg,
            },
        )
        retry_esc = _build_hermes_handoff_retry_escalation(
            run_id=run_id,
            goal_spec=final_spec,
            goal_spec_hash=goal_spec_hash,
            acceptance_spec_hash=acceptance_spec.content_hash,
            handoff_key=handoff_key,
            target_hermes_thread_id=target_hermes_thread_id,
            error_summary=err_msg,
            packet=packet,
            delib_summary=delib_summary,
        )
        return ZeusEscalationResumeResult(
            outcome="applied",
            status="failed",
            handoff_status="failed",
            summary=(
                f"AcceptanceSpec frozen ({acceptance_spec.content_hash}, "
                f"handoff_key={handoff_key}), but Hermes handoff failed (retryable): {err_msg}"
            )[:400],
            dispatched_run_ids=[run_id],
            next_escalation=retry_esc,
        )

    new_run_ids = [run.run_id for run in turn.dispatched_runs]
    run_store.append_event(
        run_id=run_id,
        stage="handoff",
        event_type="handoff.hermes_dispatched",
        actor="zeus",
        payload={
            "handoff_key": handoff_key,
            "acceptance_spec_hash": acceptance_spec.content_hash,
            "spec_path": str(spec_path),
            "source_goal_spec_hash": goal_spec_hash,
            "hermes_thread_id": target_hermes_thread_id,
            "dispatched_run_ids": new_run_ids,
        },
    )
    next_esc = extract_hermes_escalation_draft(
        run_store,
        turn,
        caller_mode="zeus_supervised",
        provider=provider,
    )
    merged_runs = list(dict.fromkeys([run_id, *new_run_ids]))
    resumed_status: DelegationStatus
    if next_esc is not None:
        resumed_status = "awaiting_human"
    elif turn.stop_reason == "unverified_claim_blocked":
        resumed_status = "failed"
    elif new_run_ids:
        resumed_status = aggregate_delegation_status(
            [r.status for r in turn.dispatched_runs], fallback="dispatched"
        )
    else:
        resumed_status = "completed"

    reply_text = turn.assistant_message.content.strip()
    summary_text = (
        reply_text
        or f"AcceptanceSpec frozen ({acceptance_spec.content_hash}) and handed off to Hermes."
    )[:400]
    return ZeusEscalationResumeResult(
        outcome="applied",
        status=resumed_status,
        handoff_status="dispatched",
        summary=summary_text,
        dispatched_run_ids=merged_runs,
        next_escalation=next_esc,
    )


def build_default_escalation_resume_bridge(
    *,
    provider: LLMProvider,
    config: ZeusConfig,
) -> EscalationResumeBridge:
    """Build the default hash-fenced bridge pushing Zeus/User rulings down to Runner or Hermes."""

    def _resume(
        project: ProjectRecord,
        packet: EscalationPacket,
        ruling: EscalationRuling,
    ) -> ZeusEscalationResumeResult:
        project_root = Path(project.root_path).expanduser().resolve()
        project_state_dir = Path(project.state_dir).expanduser().resolve()
        run_store = RunStore(project_state_dir / "olympus.db")

        effective_ruling_text = build_effective_ruling_message(packet, ruling)
        thread_locale: str | None = None
        if packet.zeus_thread_id:
            with contextlib.suppress(Exception):
                global_db = resolve_olympus_home(config.olympus_home) / "global.db"
                if global_db.is_file():
                    z_thread = GlobalStore(global_db).find_zeus_thread(packet.zeus_thread_id)
                    if z_thread is not None:
                        thread_locale = normalize_locale(z_thread.locale)

        is_hermes_level_escalation = bool(
            packet.hermes_thread_id
            and (
                packet.pause_kind == "verification_stop_loss"
                or (packet.run_id and packet.run_id.startswith("orch-"))
            )
        )
        if packet.run_id and ruling.action != "bounce_hermes" and not is_hermes_level_escalation:
            is_four_agent_ruling = packet.pause_kind == FOUR_AGENT_SPEC_RULING_PAUSE_KIND
            effective_post_action: PostApproveAction | None = None
            if is_four_agent_ruling:
                if ruling.post_approve_action in (
                    "handoff_hermes",
                    "promote_design",
                    "revise_only",
                ):
                    effective_post_action = ruling.post_approve_action
                elif ruling.selected_option_id in (
                    "handoff_hermes",
                    "promote_design",
                    "revise_only",
                ):
                    effective_post_action = cast(PostApproveAction, ruling.selected_option_id)
                elif ruling.approve_gate is True:
                    effective_post_action = "handoff_hermes"
                else:
                    effective_post_action = "revise_only"

            if is_four_agent_ruling and effective_post_action == "handoff_hermes":
                try:
                    existing_run = run_store.get_run(packet.run_id)
                except NotFoundError:
                    existing_run = None
                if (
                    existing_run is not None
                    and existing_run.get("status") == RunStatus.COMPLETED
                ):
                    existing_spec: GoalSpec | None = existing_run.get("spec")
                    if existing_spec is not None and run_store.is_approved(
                        run_id=packet.run_id,
                        target=ApprovalTarget.GOAL_SPEC,
                        target_id=existing_spec.spec_id,
                        target_hash=existing_spec.content_hash,
                    ):
                        existing_events = run_store.list_events(packet.run_id)
                        has_frozen = any(
                            ev.event_type == "handoff.acceptance_spec_frozen"
                            for ev in existing_events
                        )
                        hash_matches = (
                            not packet.artifact_hash
                            or packet.artifact_hash == existing_spec.content_hash
                        )
                        if hash_matches or has_frozen:
                            handoff_fn = _resolve_zeus_facade_callable(
                                "_handoff_approved_spec_to_hermes",
                                _handoff_approved_spec_to_hermes,
                            )
                            return handoff_fn(
                                project=project,
                                packet=packet,
                                run_store=run_store,
                                project_root=project_root,
                                project_state_dir=project_state_dir,
                                provider=provider,
                                config=config,
                                locale=thread_locale,
                            )

            session_cfg = SessionConfig(
                workspace_root=project_root,
                state_dir=project_state_dir,
                workflow_explicit=False,
                workspace_mode=project.default_workspace_mode,
                **_provider_session_overrides(provider),
                stage_driver=config.stage_driver,
                worker_driver=config.worker_driver,
                reviewer_driver=config.reviewer_driver,
                pi_provider=config.pi_provider,
                thinking_level=config.thinking_level,
                execution_drivers=config.execution_drivers,
                locale=thread_locale,
                provider_builder=lambda **_kwargs: provider,
            )
            runner = SessionRunner(session_cfg)
            outcome, envelope = runner.apply_escalation_ruling(
                run_id=packet.run_id,
                expected_artifact_hash=packet.artifact_hash,
                ruling_message=(
                    ruling.ruling_message.strip()
                    if is_four_agent_ruling
                    else effective_ruling_text
                ),
                approve_gate=ruling.approve_gate,
                selected_option_id=ruling.selected_option_id,
                fork_rulings=ruling.fork_rulings,
                post_approve_action=effective_post_action,
                accept_risk=ruling.accept_risk,
                risk_reason=ruling.risk_reason,
            )
            if outcome == "fenced" or envelope is None:
                return ZeusEscalationResumeResult(
                    outcome="fenced",
                    status="paused",
                    summary=f"Run {packet.run_id} state changed before ruling applied (fenced).",
                )

            if (
                is_four_agent_ruling
                and effective_post_action == "handoff_hermes"
                and envelope.status.value == "completed"
            ):
                handoff_fn = _resolve_zeus_facade_callable(
                    "_handoff_approved_spec_to_hermes",
                    _handoff_approved_spec_to_hermes,
                )
                return handoff_fn(
                    project=project,
                    packet=packet,
                    run_store=run_store,
                    project_root=project_root,
                    project_state_dir=project_state_dir,
                    provider=provider,
                    config=config,
                    locale=thread_locale,
                )

            next_esc = extract_run_pause_snapshot(run_store, packet.run_id)
            if next_esc is not None:
                next_esc["hermes_thread_id"] = packet.hermes_thread_id
            mapped_status: DelegationStatus = (
                "awaiting_human"
                if next_esc is not None
                else (
                    "completed"
                    if envelope.status.value == "completed"
                    else ("failed" if envelope.status.value == "failed" else "running")
                )
            )
            return ZeusEscalationResumeResult(
                outcome="applied",
                status=mapped_status,
                summary=envelope.message[:400],
                dispatched_run_ids=[packet.run_id],
                next_escalation=next_esc,
            )

        target_hermes_thread_id = packet.hermes_thread_id
        if ruling.action == "bounce_hermes" and packet.run_id:
            # Verify the paused run hasn't moved before asking Hermes for repo evidence
            run_snap = extract_run_pause_snapshot(run_store, packet.run_id)
            if run_snap is None or (
                packet.artifact_hash
                and str(run_snap.get("artifact_hash") or "") != packet.artifact_hash
            ):
                return ZeusEscalationResumeResult(
                    outcome="fenced",
                    status="paused",
                    summary=f"Run {packet.run_id} state changed before bounce applied (fenced).",
                )
            if not target_hermes_thread_id:
                target_hermes_thread_id = run_store.get_or_create_hermes_thread(
                    workspace_root=project_root
                ).thread_id

        if target_hermes_thread_id:
            global_ctx, project_ctx = resolve_hermes_context_snippets(
                project_root,
                olympus_home=config.olympus_home,
                profile_max_chars=config.profile_max_chars,
            )
            lessons_ctx = resolve_hermes_memory_lessons(
                project_root,
                query=f"{packet.question_summary}\n{effective_ruling_text}",
                olympus_home=config.olympus_home,
            )
            wait = bool(config.wait)
            executor = RunExecutionManager(
                mode="thread" if wait else "subprocess",
                state_dir=project_state_dir,
            )
            dispatcher = None
            if not config.record_only:
                align_nyx_meta = dict(
                    _build_align_nyx_metadata(
                        config.olympus_home,
                        project_slug=project.slug,
                        query=f"{packet.question_summary}\n{effective_ruling_text}",
                    )
                    or {}
                )
                if thread_locale is not None:
                    align_nyx_meta["locale"] = thread_locale
                base_session_cfg = SessionConfig(
                    workspace_root=project_root,
                    state_dir=project_state_dir,
                    workspace_mode=project.default_workspace_mode,
                    **_provider_session_overrides(provider),
                    stage_driver=config.stage_driver,
                    worker_driver=config.worker_driver,
                    reviewer_driver=config.reviewer_driver,
                    pi_provider=config.pi_provider,
                    thinking_level=config.thinking_level,
                    execution_drivers=config.execution_drivers,
                    metadata=align_nyx_meta,
                    locale=thread_locale,
                    provider_builder=lambda **_kwargs: provider,
                )
                dispatcher = executor.as_dispatcher(
                    base_config=base_session_cfg,
                    hermes_thread_id=target_hermes_thread_id,
                    wait=wait,
                )
            nyx_skills_dir = resolve_hermes_nyx_skills_dir(
                project_root,
                olympus_home=config.olympus_home,
            )
            hermes = HermesService(
                store=run_store,
                provider=provider,
                config=HermesConfig(
                    workspace_root=project_root,
                    max_steps=DEFAULT_SAFETY_MAX_STEPS,
                    default_workspace_mode=project.default_workspace_mode,
                    stage_driver=config.stage_driver,
                    worker_driver=config.worker_driver,
                    reviewer_driver=config.reviewer_driver,
                    pi_provider=config.pi_provider,
                    thinking_level=config.thinking_level,
                    fallback_driver=config.fallback_driver,
                    fallback_model=config.fallback_model,
                    execution_drivers=config.execution_drivers,
                    global_context_snippet=global_ctx,
                    project_context_snippet=project_ctx,
                    memory_lessons_snippet=lessons_ctx,
                    caller_mode="zeus_supervised",
                    enable_worker_orchestration=not config.record_only,
                    state_dir=project_state_dir,
                    nyx_skills_dir=nyx_skills_dir,
                    project_slug=project.slug,
                    olympus_home=config.olympus_home,
                    preturn_recall_config=config.preturn_recall_config,
                ),
                run_dispatcher=dispatcher,
                execution_tracker=executor,
            )
            bounce_prompt = effective_ruling_text
            if ruling.action == "bounce_hermes" and packet.run_id:
                bounce_prompt = (
                    f"Paused run {packet.run_id} (gate={packet.gate or 'none'}) needs "
                    f"repo verification: {effective_ruling_text}"
                )
            try:
                with active_delegation_scope(packet.delegation_id):
                    apply_kwargs: dict[str, Any] = {
                        "thread_id": target_hermes_thread_id,
                        "expected_artifact_hash": (
                            ""
                            if (ruling.action == "bounce_hermes" and packet.run_id)
                            else packet.artifact_hash
                        ),
                        "ruling_message": bounce_prompt,
                        "approve_gate": ruling.approve_gate,
                    }
                    if thread_locale is not None:
                        apply_kwargs["locale"] = thread_locale
                    outcome, turn = hermes.apply_escalation_ruling(
                        **apply_kwargs,
                        selected_option_id=ruling.selected_option_id,
                        is_bounce=(ruling.action == "bounce_hermes"),
                        grant_key=ruling.ruling_request_id or packet.escalation_id,
                        backing_run_id=packet.run_id,
                    )
            finally:
                hermes.close()
                executor.shutdown(wait=wait)
            if outcome == "fenced" or turn is None:
                return ZeusEscalationResumeResult(
                    outcome="fenced",
                    status="paused",
                    summary=(
                        f"Hermes thread {target_hermes_thread_id} advanced before ruling applied "
                        "(fenced)."
                    ),
                )
            next_esc = extract_hermes_escalation_draft(
                run_store,
                turn,
                caller_mode="zeus_supervised",
                provider=provider,
            )
            if ruling.action == "bounce_hermes" and packet.run_id and not turn.dispatched_runs:
                refreshed_run_snap = extract_run_pause_snapshot(run_store, packet.run_id)
                if refreshed_run_snap is not None:
                    merged_ev = list(packet.hermes_evidence)
                    reply_snippet = turn.assistant_message.content.strip()[:240]
                    if reply_snippet:
                        merged_ev.append(f"hermes_bounce_reply: {reply_snippet}")
                    refreshed_run_snap["hermes_thread_id"] = target_hermes_thread_id
                    refreshed_run_snap["hermes_evidence"] = merged_ev[:5]
                    next_esc = summarize_escalation_with_hermes(
                        provider=provider,
                        snapshot=refreshed_run_snap,
                        hermes_reply=turn.assistant_message.content.strip(),
                    )
            run_ids = [run.run_id for run in turn.dispatched_runs]
            resumed_status: DelegationStatus
            if next_esc is not None:
                resumed_status = "awaiting_human"
            elif turn.stop_reason == "paused_for_human_takeover":
                resumed_status = "paused"
            elif turn.stop_reason == "aborted_by_user":
                resumed_status = "cancelled"
            elif turn.stop_reason == "unverified_claim_blocked" or turn.stop_reason.startswith(
                "provider_error"
            ):
                resumed_status = "failed"
            elif run_ids:
                resumed_status = aggregate_delegation_status(
                    [r.status for r in turn.dispatched_runs], fallback="dispatched"
                )
            else:
                resumed_status = "completed"
            return ZeusEscalationResumeResult(
                outcome="applied",
                status=resumed_status,
                summary=turn.assistant_message.content.strip()[:400],
                dispatched_run_ids=run_ids,
                next_escalation=next_esc,
            )

        return ZeusEscalationResumeResult(
            outcome="fenced",
            status="paused",
            summary="Escalation has neither run_id nor hermes_thread_id to resume.",
        )

    return _resume

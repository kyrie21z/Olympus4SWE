"""Orchestrator worker, verification, and benchmark-guard tools for HermesToolkit."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import ValidationError

from olympus.core.contracts import HermesDispatchedRun, WorkerSpec
from olympus.core.verification_contracts import FastCheckSpec
from olympus.graph.loader import scope_entry_within_bounds
from olympus.session.hermes_catalog import _normalize_scope_paths
from olympus.session.hermes_prompts import ScopeEnforcement, WorkspaceModeName
from olympus.session.worker_orchestrator import (
    WorkerGuardrailError,
    WorkerOrchestrator,
)

_SPAWN_WORKER_IGNORED_LLM_KEYS: frozenset[str] = frozenset({"timeout_s", "max_steps"})


class _HermesOrchestratorToolsMixin:
    """Mixin supplying Hermes orchestrator worker, verification, and benchmark tools."""

    if TYPE_CHECKING:
        workspace_root: Path | None
        default_workspace_mode: WorkspaceModeName
        default_base_ref: str | None
        default_scope_paths: list[str]
        default_scope_enforcement: ScopeEnforcement | None
        _freshness_check: Callable[[], None] | None
        thread_id: str | None
        delegation_id: str | None
        locale: str | None
        _worker_orchestrator: WorkerOrchestrator | None
        dispatched_runs: list[HermesDispatchedRun]
        _last_passed_verification: dict[str, Any] | None

        def _record_trace(
            self,
            name: str,
            arguments: Mapping[str, Any],
            *,
            ok: bool,
            summary: str,
        ) -> None: ...

        def _validate_control_arguments(
            self,
            tool_name: str,
            arguments: Mapping[str, Any],
        ) -> str | None: ...

    def _require_orchestrator(self, tool_name: str) -> WorkerOrchestrator | None:
        if self._worker_orchestrator is None:
            return None
        return self._worker_orchestrator

    def _exec_update_plan(self, arguments: Mapping[str, Any]) -> str:
        arg_err = self._validate_control_arguments("update_plan", arguments)
        if arg_err is not None:
            err = f"Error: {arg_err}"
            self._record_trace("update_plan", arguments, ok=False, summary=err)
            return err
        orchestrator = self._require_orchestrator("update_plan")
        if orchestrator is None:
            err = "Error: worker orchestration is not enabled for this Hermes session."
            self._record_trace("update_plan", arguments, ok=False, summary=err)
            return err

        raw_steps = arguments.get("steps")
        if not isinstance(raw_steps, list):
            err = "Error: update_plan requires a list of 'steps'."
            self._record_trace("update_plan", arguments, ok=False, summary=err)
            return err

        thread_key = self.thread_id or "hermes-default"
        raw_summary = arguments.get("summary")
        summary_str = raw_summary if isinstance(raw_summary, str) else None
        try:
            receipt = orchestrator.update_plan(
                raw_steps,
                thread_id=thread_key,
                delegation_id=self.delegation_id,
                summary=summary_str,
            )
        except (ValidationError, WorkerGuardrailError, ValueError, RuntimeError) as exc:
            if isinstance(exc, ValidationError):
                detail = exc.errors()[0]["msg"] if exc.errors() else str(exc)
                err = f"Error: invalid update_plan payload: {detail}"
            else:
                err = f"Error: {exc}"
            self._record_trace("update_plan", arguments, ok=False, summary=err)
            return err

        run_id = str(receipt.get("run_id") or "").strip()
        if run_id and not any(r.run_id == run_id for r in self.dispatched_runs):
            self.dispatched_runs.append(
                HermesDispatchedRun(
                    run_id=run_id,
                    title=f"Hermes orchestration ({thread_key})",
                    workflow_name="hermes_orchestrator",
                    workflow_family="orchestrator",
                    dispatch_mode="autonomous",
                    status="running",
                    scope_paths=list(self.default_scope_paths),
                    rationale=summary_str or f"Soft plan ({receipt.get('step_count', 0)} steps)",
                )
            )

        self._record_trace(
            "update_plan",
            arguments,
            ok=True,
            summary=f"updated soft plan ({receipt.get('step_count', 0)} steps)",
        )
        return json.dumps(receipt, ensure_ascii=False, indent=2)

    def _exec_spawn_worker(self, arguments: Mapping[str, Any]) -> str:
        sanitized_args: Mapping[str, Any] = (
            {
                k: v
                for k, v in arguments.items()
                if k not in _SPAWN_WORKER_IGNORED_LLM_KEYS
            }
            if isinstance(arguments, Mapping)
            else arguments
        )
        arg_err = self._validate_control_arguments("spawn_worker", sanitized_args)
        if arg_err is not None:
            err = f"Error: {arg_err}"
            self._record_trace("spawn_worker", arguments, ok=False, summary=err)
            return err
        orchestrator = self._require_orchestrator("spawn_worker")
        if orchestrator is None:
            err = "Error: worker orchestration is not enabled for this Hermes session."
            self._record_trace("spawn_worker", arguments, ok=False, summary=err)
            return err
        if self._freshness_check is not None:
            self._freshness_check()

        raw_spec = dict(sanitized_args)
        is_read_only = bool(raw_spec.get("read_only", False))
        if self.default_workspace_mode == "spec_only" and not is_read_only:
            err = (
                "Error: workspace_mode is locked to 'spec_only'; "
                "only read_only=true workers may be spawned."
            )
            self._record_trace("spawn_worker", arguments, ok=False, summary=err)
            return err

        if not is_read_only and self.default_scope_paths:
            if "write_scope" not in raw_spec:
                raw_spec["write_scope"] = list(self.default_scope_paths)
            elif self.default_scope_enforcement == "strict":
                norm_req, scope_err = _normalize_scope_paths(
                    raw_spec.get("write_scope"),
                    workspace_root=self.workspace_root,
                )
                if scope_err is not None:
                    err = f"Error: {scope_err}"
                    self._record_trace("spawn_worker", arguments, ok=False, summary=err)
                    return err
                if not norm_req:
                    err = (
                        "Error: caller locked strict write_scope to "
                        f"{list(self.default_scope_paths)}; empty write_scope is forbidden."
                    )
                    self._record_trace("spawn_worker", arguments, ok=False, summary=err)
                    return err
                outside = [
                    p
                    for p in norm_req
                    if not scope_entry_within_bounds(p, self.default_scope_paths)
                ]
                if outside:
                    err = (
                        "Error: write_scope exceeds caller-locked strict scope "
                        f"{list(self.default_scope_paths)}: {outside}."
                    )
                    self._record_trace("spawn_worker", arguments, ok=False, summary=err)
                    return err
                raw_spec["write_scope"] = norm_req

        if not is_read_only and self.default_scope_enforcement == "strict":
            if raw_spec.get("strict_scope") is False:
                err = (
                    "Error: caller locked default_scope_enforcement='strict'; "
                    "strict_scope=false is forbidden."
                )
                self._record_trace("spawn_worker", arguments, ok=False, summary=err)
                return err
            raw_spec["strict_scope"] = True

        if "base_ref" not in raw_spec and self.default_base_ref:
            raw_spec["base_ref"] = self.default_base_ref

        try:
            spec = WorkerSpec.model_validate(raw_spec)
        except ValidationError as exc:
            err = f"Error: invalid spawn_worker spec: {exc.errors()[0]['msg']}"
            self._record_trace("spawn_worker", arguments, ok=False, summary=err)
            return err

        thread_key = self.thread_id or "hermes-default"
        skip_payload = orchestrator.check_redundant_verification_inspect(
            spec,
            thread_id=thread_key,
            recent_passed_verification=self._last_passed_verification,
        )
        if skip_payload is not None:
            self._record_trace(
                "spawn_worker",
                arguments,
                ok=True,
                summary=f"skipped redundant inspect worker ({skip_payload['reason']})",
            )
            return json.dumps(skip_payload, ensure_ascii=False, indent=2)

        try:
            record = orchestrator.spawn_worker(
                spec,
                thread_id=thread_key,
                delegation_id=self.delegation_id,
            )
        except (WorkerGuardrailError, ValueError, RuntimeError, OSError) as exc:
            err = f"Error: {exc}"
            self._record_trace("spawn_worker", arguments, ok=False, summary=err)
            return err

        if not spec.read_only:
            self._last_passed_verification = None

        if record.run_id and not any(r.run_id == record.run_id for r in self.dispatched_runs):
            self.dispatched_runs.append(
                HermesDispatchedRun(
                    run_id=record.run_id,
                    title=f"Hermes orchestration ({thread_key})",
                    workflow_name="hermes_orchestrator",
                    workflow_family="orchestrator",
                    dispatch_mode="autonomous",
                    status="running",
                    scope_paths=list(record.write_scope),
                    rationale=record.title,
                )
            )

        payload = {
            "worker_id": record.worker_id,
            "run_id": record.run_id,
            "title": record.title,
            "worker_role": record.worker_role,
            "status": record.status,
            "driver_name": record.driver_name,
            "model": record.model,
            "workspace_isolation": record.workspace_isolation,
            "read_only": record.read_only,
            "worktree_path": record.worktree_path,
            "base_commit": record.base_commit,
            "write_scope": record.write_scope,
            "depth": record.depth,
            "timeout_s": record.timeout_s,
            "plan_step_id": record.plan_step_id,
        }
        self._record_trace(
            "spawn_worker",
            arguments,
            ok=True,
            summary=(
                f"spawned {record.worker_id} "
                f"({record.driver_name}, {record.workspace_isolation})"
            ),
        )
        return json.dumps(payload, ensure_ascii=False, indent=2)

    def _exec_check_workers(self, arguments: Mapping[str, Any]) -> str:
        arg_err = self._validate_control_arguments("check_workers", arguments)
        if arg_err is not None:
            err = f"Error: {arg_err}"
            self._record_trace("check_workers", arguments, ok=False, summary=err)
            return err
        orchestrator = self._require_orchestrator("check_workers")
        if orchestrator is None:
            err = "Error: worker orchestration is not enabled for this Hermes session."
            self._record_trace("check_workers", arguments, ok=False, summary=err)
            return err

        thread_key = self.thread_id or "hermes-default"
        worker_ids = arguments.get("worker_ids")
        wait = bool(arguments.get("wait", False))
        wait_for = str(arguments.get("wait_for") or "any")
        wait_timeout = arguments.get("wait_timeout_s")
        records = orchestrator.check_workers(
            thread_id=thread_key,
            worker_ids=worker_ids if isinstance(worker_ids, list) else None,
            wait=wait,
            wait_for=wait_for,
            wait_timeout_s=float(wait_timeout) if isinstance(wait_timeout, int) else None,
        )
        items = [
            {
                "worker_id": rec.worker_id,
                "title": rec.title,
                "worker_role": rec.worker_role,
                "status": rec.status,
                "driver_name": rec.driver_name,
                "read_only": rec.read_only,
                "write_scope": rec.write_scope,
                "steps_taken": rec.steps_taken,
                "input_tokens": rec.input_tokens,
                "output_tokens": rec.output_tokens,
                "changed_files": rec.changed_files,
                "diff_stat": rec.diff_stat,
                "diff_patch_path": rec.diff_patch_path,
                "promoted": rec.promoted,
                "final_summary": rec.final_summary,
                "error_message": rec.error_message,
            }
            for rec in records
        ]
        payload: dict[str, Any] = {
            "workers": items,
            "active_worker_ids": orchestrator.active_worker_ids(thread_id=thread_key),
            "budget": orchestrator.budget_summary(thread_key),
        }
        self._record_trace(
            "check_workers",
            arguments,
            ok=True,
            summary=f"checked {len(items)} worker(s), active={len(payload['active_worker_ids'])}",
        )
        return json.dumps(payload, ensure_ascii=False, indent=2)

    def _exec_cancel_worker(self, arguments: Mapping[str, Any]) -> str:
        arg_err = self._validate_control_arguments("cancel_worker", arguments)
        if arg_err is not None:
            err = f"Error: {arg_err}"
            self._record_trace("cancel_worker", arguments, ok=False, summary=err)
            return err
        orchestrator = self._require_orchestrator("cancel_worker")
        if orchestrator is None:
            err = "Error: worker orchestration is not enabled for this Hermes session."
            self._record_trace("cancel_worker", arguments, ok=False, summary=err)
            return err

        worker_id = str(arguments.get("worker_id") or "").strip()
        if not worker_id:
            err = "Error: cancel_worker requires a non-empty 'worker_id'."
            self._record_trace("cancel_worker", arguments, ok=False, summary=err)
            return err
        reason = str(arguments.get("reason") or "Cancelled by Hermes orchestrator").strip()
        try:
            record = orchestrator.cancel_worker(
                worker_id,
                thread_id=self.thread_id,
                reason=reason,
            )
        except WorkerGuardrailError as exc:
            err = f"Error: {exc}"
            self._record_trace("cancel_worker", arguments, ok=False, summary=err)
            return err

        payload = {
            "worker_id": record.worker_id,
            "status": record.status,
            "error_message": record.error_message,
        }
        self._record_trace(
            "cancel_worker",
            arguments,
            ok=True,
            summary=f"cancelled {record.worker_id} -> {record.status}",
        )
        return json.dumps(payload, ensure_ascii=False, indent=2)

    def _exec_promote_worker_changes(self, arguments: Mapping[str, Any]) -> str:
        arg_err = self._validate_control_arguments("promote_worker_changes", arguments)
        if arg_err is not None:
            err = f"Error: {arg_err}"
            self._record_trace("promote_worker_changes", arguments, ok=False, summary=err)
            return err
        orchestrator = self._require_orchestrator("promote_worker_changes")
        if orchestrator is None:
            err = "Error: worker orchestration is not enabled for this Hermes session."
            self._record_trace("promote_worker_changes", arguments, ok=False, summary=err)
            return err
        if self._freshness_check is not None:
            self._freshness_check()

        if self.default_workspace_mode == "spec_only":
            err = (
                "Error: workspace_mode is locked to 'spec_only'; "
                "promoting workspace edits is forbidden."
            )
            self._record_trace("promote_worker_changes", arguments, ok=False, summary=err)
            return err

        worker_id = str(arguments.get("worker_id") or "").strip()
        if not worker_id:
            err = "Error: promote_worker_changes requires a non-empty 'worker_id'."
            self._record_trace("promote_worker_changes", arguments, ok=False, summary=err)
            return err

        allowed_scope = arguments.get("allowed_write_scope")
        forbidden_globs = arguments.get("forbidden_globs")
        strict_scope = arguments.get("strict_scope")
        dry_run = bool(arguments.get("dry_run", False))

        if self.default_scope_enforcement == "strict":
            if strict_scope is False:
                err = (
                    "Error: caller locked default_scope_enforcement='strict'; "
                    "cannot relax strict_scope during promotion."
                )
                self._record_trace("promote_worker_changes", arguments, ok=False, summary=err)
                return err
            if isinstance(allowed_scope, list) and self.default_scope_paths:
                norm_allowed, scope_err = _normalize_scope_paths(
                    allowed_scope,
                    workspace_root=self.workspace_root,
                )
                if scope_err is not None:
                    err = f"Error: {scope_err}"
                    self._record_trace("promote_worker_changes", arguments, ok=False, summary=err)
                    return err
                outside = [
                    p
                    for p in norm_allowed
                    if not scope_entry_within_bounds(p, self.default_scope_paths)
                ]
                if not norm_allowed or outside:
                    err = (
                        "Error: allowed_write_scope exceeds caller-locked strict scope "
                        f"{list(self.default_scope_paths)}: {outside}."
                    )
                    self._record_trace("promote_worker_changes", arguments, ok=False, summary=err)
                    return err
                allowed_scope = norm_allowed
        try:
            receipt = orchestrator.promote_worker_changes(
                worker_id,
                thread_id=self.thread_id,
                allowed_write_scope=allowed_scope if isinstance(allowed_scope, list) else None,
                forbidden_globs=forbidden_globs if isinstance(forbidden_globs, list) else None,
                strict_scope=strict_scope if isinstance(strict_scope, bool) else None,
                dry_run=dry_run,
            )
        except (WorkerGuardrailError, ValueError, OSError) as exc:
            err = f"Error: {exc}"
            self._record_trace("promote_worker_changes", arguments, ok=False, summary=err)
            return err

        ok = receipt.promoted or (
            dry_run and receipt.diff_gate_passed and not receipt.conflict_paths
        )
        self._record_trace(
            "promote_worker_changes",
            arguments,
            ok=ok,
            summary=(
                f"promoted {worker_id} ({len(receipt.promoted_paths)} files)"
                if receipt.promoted
                else (receipt.rejection_reason or f"dry_run {worker_id}")
            ),
        )
        return receipt.model_dump_json(indent=2)

    def _exec_deliver_worker_branch(self, arguments: Mapping[str, Any]) -> str:
        arg_err = self._validate_control_arguments("deliver_worker_branch", arguments)
        if arg_err is not None:
            err = f"Error: {arg_err}"
            self._record_trace("deliver_worker_branch", arguments, ok=False, summary=err)
            return err
        orchestrator = self._require_orchestrator("deliver_worker_branch")
        if orchestrator is None or self.thread_id is None:
            err = "Error: worker orchestration is not enabled for deliver_worker_branch."
            self._record_trace("deliver_worker_branch", arguments, ok=False, summary=err)
            return err
        if self._freshness_check is not None:
            self._freshness_check()

        if self.default_workspace_mode == "spec_only":
            err = (
                "Error: workspace_mode is locked to 'spec_only'; "
                "delivering branch edits is forbidden."
            )
            self._record_trace("deliver_worker_branch", arguments, ok=False, summary=err)
            return err

        branch_name = str(arguments.get("branch_name") or "").strip()
        if not branch_name:
            err = "Error: deliver_worker_branch requires a non-empty 'branch_name'."
            self._record_trace("deliver_worker_branch", arguments, ok=False, summary=err)
            return err

        raw_worker_ids = arguments.get("worker_ids") or ()
        worker_ids = [str(w).strip() for w in raw_worker_ids if str(w).strip()]
        allowed_scope = arguments.get("allowed_write_scope")
        forbidden_globs = arguments.get("forbidden_globs")
        strict_scope = bool(arguments.get("strict_scope", False))

        try:
            result = orchestrator.deliver_worker_branch(
                self.thread_id,
                branch_name=branch_name,
                commit_message=(
                    str(arguments["commit_message"]).strip()
                    if arguments.get("commit_message") is not None
                    else None
                ),
                worker_ids=worker_ids,
                base_ref=(
                    str(arguments["base_ref"]).strip()
                    if arguments.get("base_ref") is not None
                    else None
                ),
                push=bool(arguments.get("push", True)),
                create_pr=bool(arguments.get("create_pr", False)),
                pr_title=(
                    str(arguments["pr_title"]).strip()
                    if arguments.get("pr_title") is not None
                    else None
                ),
                pr_body=(
                    str(arguments["pr_body"])
                    if arguments.get("pr_body") is not None
                    else None
                ),
                pr_base=(
                    str(arguments["pr_base"]).strip()
                    if arguments.get("pr_base") is not None
                    else None
                ),
                pr_draft=bool(arguments.get("pr_draft", False)),
                allowed_write_scope=allowed_scope if isinstance(allowed_scope, list) else None,
                forbidden_globs=forbidden_globs if isinstance(forbidden_globs, list) else (),
                strict_scope=strict_scope,
            )
        except (WorkerGuardrailError, ValueError, OSError) as exc:
            err = f"Error: {exc}"
            self._record_trace("deliver_worker_branch", arguments, ok=False, summary=err)
            return err

        pr_note = f" PR #{result['pr_number']}" if result.get("pr_number") else ""
        self._record_trace(
            "deliver_worker_branch",
            arguments,
            ok=True,
            summary=(
                f"delivered {result['branch_name']} ({str(result.get('head_sha', ''))[:8]}"
                f"{pr_note}, pushed={result.get('pushed')})"
            ),
        )
        return json.dumps(result, indent=2, ensure_ascii=False)

    def _exec_watch_pr_ci(self, arguments: Mapping[str, Any]) -> str:
        arg_err = self._validate_control_arguments("watch_pr_ci", arguments)
        if arg_err is not None:
            err = f"Error: {arg_err}"
            self._record_trace("watch_pr_ci", arguments, ok=False, summary=err)
            return err
        orchestrator = self._require_orchestrator("watch_pr_ci")
        if orchestrator is None or self.thread_id is None:
            err = "Error: worker orchestration is not enabled for watch_pr_ci."
            self._record_trace("watch_pr_ci", arguments, ok=False, summary=err)
            return err
        if self._freshness_check is not None:
            self._freshness_check()

        raw_pr_number = arguments.get("pr_number")
        if (
            not isinstance(raw_pr_number, int)
            or isinstance(raw_pr_number, bool)
            or raw_pr_number < 1
        ):
            err = "Error: watch_pr_ci requires a positive integer 'pr_number'."
            self._record_trace("watch_pr_ci", arguments, ok=False, summary=err)
            return err

        try:
            result = orchestrator.watch_pr_ci(
                self.thread_id,
                pr_number=raw_pr_number,
                branch_name=(
                    str(arguments["branch_name"]).strip()
                    if arguments.get("branch_name") is not None
                    else None
                ),
                poll_interval_s=float(arguments.get("poll_interval_s", 10.0)),
                timeout_s=float(arguments.get("timeout_s", 600.0)),
                wait_for_checks_grace_s=float(arguments.get("wait_for_checks_grace_s", 20.0)),
                max_log_chars=int(arguments.get("max_log_chars", 3000)),
            )
        except (WorkerGuardrailError, ValueError, OSError) as exc:
            err = f"Error: {exc}"
            self._record_trace("watch_pr_ci", arguments, ok=False, summary=err)
            return err

        status = str(result.get("status") or "unknown")
        self._record_trace(
            "watch_pr_ci",
            arguments,
            ok=(status == "passed"),
            summary=(
                f"PR #{raw_pr_number} status={status} "
                f"round={result.get('remediation_round')}/{result.get('max_remediation_rounds')}"
            ),
        )
        return json.dumps(result, indent=2, ensure_ascii=False)

    def _exec_prepare_acceptance_spec(self, arguments: dict[str, Any]) -> str:
        orchestrator = self._require_orchestrator("prepare_acceptance_spec")
        if orchestrator is None or self.thread_id is None:
            return "Error: Worker orchestrator is not enabled for prepare_acceptance_spec."
        task_summary = str(arguments.get("task_summary") or "").strip()
        if not task_summary:
            err = "Error: task_summary must be a non-empty string."
            self._record_trace("prepare_acceptance_spec", arguments, ok=False, summary=err)
            return err
        try:
            result = orchestrator.prepare_acceptance_spec(
                self.thread_id,
                task_summary=task_summary,
                risk_tier=arguments.get("risk_tier"),
                changed_paths=arguments.get("changed_paths") or (),
                custom_criteria=arguments.get("custom_criteria") or (),
                freeze=bool(arguments.get("freeze", False)),
                frozen_by=str(arguments.get("frozen_by") or "hermes_low_risk_auto"),
            )
        except (WorkerGuardrailError, ValueError, OSError) as exc:
            err = f"Error: {exc}"
            self._record_trace("prepare_acceptance_spec", arguments, ok=False, summary=err)
            return err
        self._record_trace(
            "prepare_acceptance_spec",
            arguments,
            ok=True,
            summary=(
                f"frozen {result.get('spec_hash')}"
                if result.get("frozen")
                else f"draft checklist ({result.get('risk_tier')})"
            ),
        )
        return json.dumps(result, indent=2, ensure_ascii=False)

    def _exec_run_local_fast_checks(self, arguments: dict[str, Any]) -> str:
        orchestrator = self._require_orchestrator("run_local_fast_checks")
        if orchestrator is None or self.thread_id is None:
            return "Error: Worker orchestrator is not enabled for run_local_fast_checks."
        raw_extra = arguments.get("extra_checks") or []
        extra_specs: list[FastCheckSpec] = []
        if isinstance(raw_extra, list):
            for entry in raw_extra:
                try:
                    extra_specs.append(FastCheckSpec.model_validate(entry))
                except Exception as exc:  # noqa: BLE001
                    err = f"Error: invalid extra_checks entry: {exc}"
                    self._record_trace("run_local_fast_checks", arguments, ok=False, summary=err)
                    return err
        try:
            report = orchestrator.run_local_fast_checks(
                self.thread_id,
                worker_id=(
                    str(arguments["worker_id"]).strip()
                    if arguments.get("worker_id")
                    else None
                ),
                branch_name=(
                    str(arguments["branch_name"]).strip()
                    if arguments.get("branch_name")
                    else None
                ),
                extra_checks=extra_specs,
            )
        except (WorkerGuardrailError, ValueError, OSError) as exc:
            err = f"Error: {exc}"
            self._record_trace("run_local_fast_checks", arguments, ok=False, summary=err)
            return err
        self._record_trace(
            "run_local_fast_checks",
            arguments,
            ok=report.passed,
            summary=(
                f"fast checks passed ({len(report.checks)} checks)"
                if report.passed
                else f"fast checks failed: {report.remediation_summary[:180]}"
            ),
        )
        return report.model_dump_json(indent=2)

    def _exec_run_independent_verification(self, arguments: dict[str, Any]) -> str:
        orchestrator = self._require_orchestrator("run_independent_verification")
        if orchestrator is None or self.thread_id is None:
            return "Error: Worker orchestrator is not enabled for run_independent_verification."
        try:
            verify_kwargs: dict[str, Any] = {
                "worker_id": (
                    str(arguments["worker_id"]).strip()
                    if arguments.get("worker_id")
                    else None
                ),
                "branch_name": (
                    str(arguments["branch_name"]).strip()
                    if arguments.get("branch_name")
                    else None
                ),
                "risk_tier": arguments.get("risk_tier"),
                "focus_domains": arguments.get("focus_domains") or (),
                "acceptance_spec_hash": (
                    str(arguments["acceptance_spec_hash"]).strip()
                    if arguments.get("acceptance_spec_hash")
                    else None
                ),
                "driver": (
                    str(arguments["driver"]).strip() if arguments.get("driver") else None
                ),
                "model": (str(arguments["model"]).strip() if arguments.get("model") else None),
                "timeout_s": int(arguments.get("timeout_s") or 600),
            }
            if self.locale is not None:
                verify_kwargs["locale"] = self.locale
            result = orchestrator.run_independent_verification(
                self.thread_id,
                **verify_kwargs,
            )
        except (WorkerGuardrailError, ValueError, OSError) as exc:
            err = f"Error: {exc}"
            self._record_trace("run_independent_verification", arguments, ok=False, summary=err)
            return err
        verdict = str(result.get("verdict") or "fail")
        if verdict == "pass":
            raw_receipt = result.get("receipt")
            receipt_obj = raw_receipt if isinstance(raw_receipt, Mapping) else {}
            raw_artifacts = result.get("artifact_paths")
            if not isinstance(raw_artifacts, list):
                fallback_artifacts = receipt_obj.get("artifact_paths")
                raw_artifacts = fallback_artifacts if isinstance(fallback_artifacts, list) else []
            self._last_passed_verification = {
                "round_index": result.get("round_index"),
                "verdict": verdict,
                "receipt_path": result.get("receipt_path"),
                "receipt_hash": result.get("receipt_hash") or receipt_obj.get("content_hash"),
                "receipt_summary": (
                    result.get("receipt_summary") or receipt_obj.get("summary") or ""
                ),
                "artifact_paths": list(raw_artifacts),
            }
        else:
            self._last_passed_verification = None
        self._record_trace(
            "run_independent_verification",
            arguments,
            ok=(verdict == "pass"),
            summary=(
                f"round {result.get('round_index')}/{result.get('max_rounds')} "
                f"verdict={verdict} stop_loss={result.get('stop_loss_triggered')}"
            ),
        )
        return json.dumps(result, indent=2, ensure_ascii=False)

    def _exec_benchmark_guard_freeze(self, arguments: dict[str, Any]) -> str:
        arg_err = self._validate_control_arguments("benchmark_guard_freeze", arguments)
        if arg_err is not None:
            err = f"Error: {arg_err}"
            self._record_trace("benchmark_guard_freeze", arguments, ok=False, summary=err)
            return err
        orchestrator = self._require_orchestrator("benchmark_guard_freeze")
        if orchestrator is None or self.thread_id is None:
            return "Error: Worker orchestrator is not enabled for benchmark_guard_freeze."
        raw_direction = arguments.get("direction") or "lower_is_better"
        direction: Literal["lower_is_better", "higher_is_better"] = (
            "higher_is_better" if raw_direction == "higher_is_better" else "lower_is_better"
        )
        try:
            result = orchestrator.benchmark_guard_freeze(
                self.thread_id,
                frozen_paths=arguments["frozen_paths"],
                command=str(arguments["command"]).strip(),
                metric_regex=str(arguments["metric_regex"]),
                direction=direction,
                equivalence_cmd=(
                    str(arguments["equivalence_cmd"]).strip()
                    if arguments.get("equivalence_cmd")
                    else None
                ),
                worker_id=(
                    str(arguments["worker_id"]).strip()
                    if arguments.get("worker_id")
                    else None
                ),
                timeout_s=int(arguments.get("timeout_s") or 60),
            )
        except (WorkerGuardrailError, KeyError, ValueError, OSError) as exc:
            err = f"Error: {exc}"
            self._record_trace("benchmark_guard_freeze", arguments, ok=False, summary=err)
            return err
        run_id = str(result.get("run_id") or "").strip()
        if run_id and not any(r.run_id == run_id for r in self.dispatched_runs):
            self.dispatched_runs.append(
                HermesDispatchedRun(
                    run_id=run_id,
                    title=f"Hermes orchestration ({self.thread_id})",
                    workflow_name="hermes_orchestrator",
                    workflow_family="orchestrator",
                    dispatch_mode="autonomous",
                    status="running",
                    scope_paths=[],
                    rationale=f"benchmark_guard_freeze ({result.get('guard_id')})",
                )
            )
        self._record_trace(
            "benchmark_guard_freeze",
            arguments,
            ok=True,
            summary=(
                f"guard={result.get('guard_id')} baseline={result.get('baseline_metric')} "
                f"commit={str(result.get('baseline_commit') or '')[:10]}"
            ),
        )
        return json.dumps(result, indent=2, ensure_ascii=False)

    def _exec_benchmark_guard_evaluate(self, arguments: dict[str, Any]) -> str:
        arg_err = self._validate_control_arguments("benchmark_guard_evaluate", arguments)
        if arg_err is not None:
            err = f"Error: {arg_err}"
            self._record_trace("benchmark_guard_evaluate", arguments, ok=False, summary=err)
            return err
        orchestrator = self._require_orchestrator("benchmark_guard_evaluate")
        if orchestrator is None or self.thread_id is None:
            return "Error: Worker orchestrator is not enabled for benchmark_guard_evaluate."
        try:
            result = orchestrator.benchmark_guard_evaluate(
                self.thread_id,
                guard_id=(
                    str(arguments["guard_id"]).strip()
                    if arguments.get("guard_id")
                    else None
                ),
                equivalence_cmd=(
                    str(arguments["equivalence_cmd"]).strip()
                    if arguments.get("equivalence_cmd")
                    else None
                ),
                hypothesis=str(arguments.get("hypothesis") or ""),
            )
        except (WorkerGuardrailError, KeyError, ValueError, OSError) as exc:
            err = f"Error: {exc}"
            self._record_trace("benchmark_guard_evaluate", arguments, ok=False, summary=err)
            return err
        decision = str(result.get("decision") or "revert")
        run_id = str(result.get("run_id") or "").strip()
        if run_id and not any(r.run_id == run_id for r in self.dispatched_runs):
            self.dispatched_runs.append(
                HermesDispatchedRun(
                    run_id=run_id,
                    title=f"Hermes orchestration ({self.thread_id})",
                    workflow_name="hermes_orchestrator",
                    workflow_family="orchestrator",
                    dispatch_mode="autonomous",
                    status="running",
                    scope_paths=[],
                    rationale=f"benchmark_guard_evaluate ({decision})",
                )
            )
        self._record_trace(
            "benchmark_guard_evaluate",
            arguments,
            ok=(decision != "tamper_rejected"),
            summary=(
                f"guard={result.get('guard_id')} round={result.get('round_index')} "
                f"decision={decision} current={result.get('current')} "
                f"best={result.get('best')} speedup_pct={result.get('speedup_pct')}"
            ),
        )
        return json.dumps(result, indent=2, ensure_ascii=False)

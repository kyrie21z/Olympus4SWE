"""Unit and integration tests for Zeus automatic async delegation completion reports."""

from __future__ import annotations

import base64
import json
import threading
import time
from pathlib import Path
from typing import Any

from olympus.core.contracts import (
    DelegationRecord,
    ProjectRecord,
    RunMode,
    RunStatus,
)
from olympus.core.global_contracts import (
    FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
    EscalationPacket,
    SymmetricOption,
)
from olympus.core.global_store import GlobalStore
from olympus.core.store import RunStore
from olympus.core.verification_contracts import (
    VerificationFinding,
    VerificationItemResult,
    VerificationReceipt,
)
from olympus.harness.driver import ActiveTurnHandle, DriverTurnRequest, TurnOutcome
from olympus.providers.types import LLMResponse, MockLLMProvider
from olympus.session.zeus import ZeusConfig, ZeusService
from olympus.session.zeus_bridges import ProjectHermesBridgeRunner
from olympus.session.zeus_contracts import (
    AsyncDelegationCompletionEvent,
    ZeusEscalationResumeResult,
    ZeusProjectDelegationResult,
)
from olympus.web.supervisor import RunSupervisor
from olympus.web.zeus_completion_report import (
    build_deterministic_completion_report,
    completion_report_message_id,
    extract_completion_dossier,
    reconcile_completion_markdown,
)
from olympus.web.zeus_schemas import (
    ResolveEscalationRequest,
    SendZeusMessageRequest,
)
from olympus.web.zeus_service import ZeusWebBridge

_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _setup_project_with_receipt(
    tmp_path: Path,
    *,
    slug: str = "demo-app",
    run_id: str = "run_demo_001",
    verdict: str = "pass",
    image_names: tuple[str, ...] = ("final_light.png", "final_dark.png"),
) -> tuple[Path, GlobalStore, ProjectRecord, str, str]:
    olympus_home = tmp_path / "olympus_home"
    olympus_home.mkdir(parents=True, exist_ok=True)
    global_store = GlobalStore(olympus_home / "global.db")

    repo_root = tmp_path / "repos" / slug
    repo_root.mkdir(parents=True, exist_ok=True)
    state_dir = olympus_home / "projects" / slug
    state_dir.mkdir(parents=True, exist_ok=True)

    context_path = state_dir / "context.md"
    context_path.write_text("# Demo App\n", encoding="utf-8")
    project = global_store.create_project(
        ProjectRecord(
            name="Demo App",
            slug=slug,
            root_path=str(repo_root),
            state_dir=str(state_dir),
            context_path=str(context_path),
        )
    )
    thread = global_store.get_or_create_zeus_thread()
    user_msg = global_store.append_zeus_message(
        thread_id=thread.thread_id,
        role="user",
        content="请帮我修复 demo-app 的登录页并截图验收",
        project_id=project.project_id,
        project_slug=project.slug,
    )
    delegation = global_store.create_delegation(
        DelegationRecord(
            zeus_thread_id=thread.thread_id,
            zeus_message_id=user_msg.message_id,
            project_id=project.project_id,
            kind="project_hermes",
            objective="修复登录页样式并完成亮暗主题验收",
            status="running",
            dispatched_run_ids=[run_id],
        )
    )

    proj_run_store = RunStore(state_dir / "olympus.db")
    created_run_id = proj_run_store.create_run(
        run_id=run_id,
        title="修复登录页样式",
        mode=RunMode.EXECUTION,
        workflow_name="pstack_bugfix",
        workspace_root=repo_root,
    )
    proj_run_store.set_run_status(
        created_run_id,
        RunStatus.COMPLETED if verdict == "pass" else RunStatus.FAILED,
        actor="argus",
    )

    artifacts_dir = state_dir / "verification" / "receipts" / run_id / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    artifact_refs: list[str] = []
    for name in image_names:
        img_path = artifacts_dir / name
        img_path.write_bytes(_TINY_PNG)
        artifact_refs.append(str(img_path))

    receipt = VerificationReceipt(
        receipt_id=f"vrcpt_{run_id}_r1",
        run_id=run_id,
        project_slug=slug,
        round_index=1,
        max_rounds=3,
        verdict="pass" if verdict == "pass" else "fail",
        items=[
            VerificationItemResult(
                item_id="ac-1",
                source="acceptance_spec",
                title="登录页亮色与暗色渲染正常",
                status="passed" if verdict == "pass" else "failed",
                evidence_ref=artifact_refs[0] if artifact_refs else "",
                observed="Chromium 亮暗主题均正常加载",
            ),
            VerificationItemResult(
                item_id="ac-2",
                source="acceptance_spec",
                title="移动端无水平溢出",
                status="passed",
                evidence_ref=artifact_refs[1] if len(artifact_refs) > 1 else "",
                observed="scrollWidth <= clientWidth",
            ),
        ],
        findings=(
            [
                VerificationFinding(
                    severity="blocking",
                    title="暗色模式下按钮对比度不足",
                    description="登录按钮在暗色模式下文本对比度低于 4.5:1",
                    evidence_ref=artifact_refs[0] if artifact_refs else "",
                )
            ]
            if verdict != "pass"
            else [
                VerificationFinding(
                    severity="advisory",
                    title="建议补充键盘焦点样式测试",
                    description="表单输入框焦点轮廓可进一步增强",
                )
            ]
        ),
        artifact_paths=artifact_refs,
        acceptance_total=2,
        acceptance_passed=2 if verdict == "pass" else 1,
        acceptance_failed=0 if verdict == "pass" else 1,
        summary="登录页修复与视觉验收完成",
    )
    receipt_file = state_dir / "verification" / "receipts" / run_id / "round_01.json"
    receipt_file.write_text(
        json.dumps(receipt.model_dump(mode="json"), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    return olympus_home, global_store, project, thread.thread_id, delegation.delegation_id


def test_bridge_runner_on_completion_is_terminal_only_full_reply_and_idempotent(
    tmp_path: Path,
) -> None:
    olympus_home, global_store, project, thread_id, delegation_id = _setup_project_with_receipt(
        tmp_path
    )
    received: list[AsyncDelegationCompletionEvent] = []

    runner = ProjectHermesBridgeRunner(
        provider=MockLLMProvider(),
        config=ZeusConfig(olympus_home=olympus_home),
        store=global_store,
        on_completion=received.append,
    )

    # Non-terminal awaiting_human must NOT fire on_completion
    runner._persist_async_result(
        target_store=global_store,
        project=project,
        delegation_id=delegation_id,
        result=ZeusProjectDelegationResult(
            hermes_thread_id="hthread_1",
            dispatched_run_ids=["run_demo_001"],
            status="awaiting_human",
            summary="Need human input",
            assistant_reply="Need human input",
            needs_human=True,
        ),
    )
    assert received == []

    # Terminal completed fires once with FULL (>400 chars) assistant_reply & merged_run_ids
    full_reply = "A" * 520 + " — 详细交付说明保留完整内容"
    terminal_res = ZeusProjectDelegationResult(
        hermes_thread_id="hthread_1",
        dispatched_run_ids=["run_demo_001", "run_demo_002"],
        status="completed",
        summary="",
        assistant_reply=full_reply,
    )
    runner._persist_async_result(
        target_store=global_store,
        project=project,
        delegation_id=delegation_id,
        result=terminal_res,
    )
    # Second call with same delegation_id must be strictly deduplicated
    runner._persist_async_result(
        target_store=global_store,
        project=project,
        delegation_id=delegation_id,
        result=terminal_res,
    )

    assert len(received) == 1
    ev = received[0]
    assert ev.delegation_id == delegation_id
    assert ev.zeus_thread_id == thread_id
    assert ev.status == "completed"
    assert ev.assistant_reply == full_reply
    assert len(ev.assistant_reply) > 400
    assert ev.project.slug == project.slug
    assert "run_demo_001" in ev.merged_run_ids
    assert "run_demo_002" in ev.merged_run_ids

    # Async failure path also triggers on_completion once for a new delegation
    del2 = global_store.create_delegation(
        DelegationRecord(
            zeus_thread_id=thread_id,
            zeus_message_id=None,
            project_id=project.project_id,
            kind="project_hermes",
            objective="失败分支测试",
            status="running",
            dispatched_run_ids=["run_demo_001"],
        )
    )
    runner._persist_async_failure(
        target_store=global_store,
        delegation_id=del2.delegation_id,
        thread_id="hthread_2",
        project_slug=project.slug,
        exc=RuntimeError("boom"),
        project=project,
    )
    runner._persist_async_failure(
        target_store=global_store,
        delegation_id=del2.delegation_id,
        thread_id="hthread_2",
        project_slug=project.slug,
        exc=RuntimeError("boom"),
        project=project,
    )
    assert len(received) == 2
    assert received[1].delegation_id == del2.delegation_id
    assert received[1].status == "failed"
    assert "boom" in (received[1].error or "")


def test_extract_completion_dossier_screenshots_security_and_priority(tmp_path: Path) -> None:
    olympus_home, _store, project, thread_id, delegation_id = _setup_project_with_receipt(
        tmp_path,
        slug="demo-app",
        run_id="run_demo_001",
        image_names=(
            "01_misc.png",
            "02_final_overview.png",
            "03_vision_dark.webp",
            "04_desktop_light.jpg",
            "05_extra_tail.png",
            "06_another.png",
        ),
    )
    # Plant unsafe outside file & symlink inside artifacts dir
    outside = tmp_path / "secret.png"
    outside.write_bytes(_TINY_PNG)
    artifacts_dir = (
        olympus_home
        / "projects"
        / "demo-app"
        / "verification"
        / "receipts"
        / "run_demo_001"
        / "artifacts"
    )
    escape_link = artifacts_dir / "escape_symlink.png"
    escape_link.symlink_to(outside)
    # Plant non-image log file
    (artifacts_dir / "trace.log").write_text("ok", encoding="utf-8")

    dossier = extract_completion_dossier(
        olympus_home=olympus_home,
        project=project,
        delegation_id=delegation_id,
        zeus_thread_id=thread_id,
        status="completed",
        objective="修复登录页样式并验收",
        assistant_reply="已完成全部修复并通过验货",
        summary="已完成",
        merged_run_ids=("run_demo_001",),
    )

    assert dossier.run_facts
    assert dossier.run_facts[0].run_id == "run_demo_001"
    assert dossier.run_facts[0].status == "completed"
    assert dossier.receipt_stats is not None
    assert dossier.receipt_stats.verdict == "pass"
    assert dossier.receipt_stats.passed_count == 2
    assert dossier.receipt_stats.failed_count == 0
    assert dossier.receipt_stats.unverified_count == 0
    assert len(dossier.screenshots) == 4
    for shot in dossier.screenshots:
        assert shot.url.startswith(
            "/api/projects/demo-app/verification-artifacts/receipts/run_demo_001/artifacts/"
        )
        assert "escape_symlink" not in shot.url
        assert "secret" not in shot.url
        assert not shot.url.endswith(".log")

    # Reconciler strips hallucinated verification URLs and appends missing verified shots
    raw_llm = (
        "任务已完成。\n"
        "![伪造](/api/projects/demo-app/verification-artifacts/receipts/fake/artifacts/nope.png)"
    )
    reconciled = reconcile_completion_markdown(raw_llm, dossier)
    assert "receipts/fake" not in reconciled
    for shot in dossier.screenshots:
        assert shot.url in reconciled


def test_readonly_completion_summary_hard_anti_recursion_fence_driver_and_provider(
    tmp_path: Path,
) -> None:
    olympus_home, _store, project, _thread_id, _del_id = _setup_project_with_receipt(tmp_path)

    captured_requests: list[DriverTurnRequest] = []

    class _FakeDriver:
        name = "fake-pi"

        def run_turn(
            self,
            request: DriverTurnRequest,
            on_handle: Any = None,
        ) -> TurnOutcome:
            captured_requests.append(request)
            return TurnOutcome(
                completed=True,
                stop_reason="completed",
                final_content="项目已完成，核心验收全部通过。",
                steps_taken=1,
            )

    zeus_driver_svc = ZeusService(
        provider=MockLLMProvider(),
        config=ZeusConfig(olympus_home=olympus_home),
        host_driver=_FakeDriver(),  # type: ignore[arg-type]
    )
    out = zeus_driver_svc.run_readonly_completion_summary(
        prompt="summarize",
        system_instructions="readonly",
        project=project,
        timeout_seconds=5.0,
    )
    assert "项目已完成" in out
    assert len(captured_requests) == 1
    req = captured_requests[0]
    assert req.read_only is True
    assert req.disable_tools is True
    assert req.host_exec_mode is False
    assert req.mcp_servers == []
    assert req.write_scope == []
    assert req.session_dir is None
    assert req.session_id is None

    # Provider fallback path also enforces tools=[]
    seen_tools: list[Any] = []

    class _SpyProvider(MockLLMProvider):
        def complete(
            self,
            messages: Any,
            *,
            tools: Any = None,
            temperature: float = 0.0,
            max_tokens: int | None = None,
        ) -> LLMResponse:
            seen_tools.append(tools)
            return LLMResponse(content="只读汇报完成。")

    zeus_provider_svc = ZeusService(
        provider=_SpyProvider(),
        config=ZeusConfig(olympus_home=olympus_home),
        host_driver=None,
    )
    zeus_provider_svc._resolve_host_driver = lambda: None  # type: ignore[method-assign]
    out2 = zeus_provider_svc.run_readonly_completion_summary(
        prompt="summarize",
        system_instructions="readonly",
        project=project,
        timeout_seconds=5.0,
    )
    assert out2 == "只读汇报完成。"
    assert seen_tools == [[]]


def test_zeus_web_bridge_serializes_with_active_user_turn_and_never_creates_fake_user_msg(
    tmp_path: Path,
) -> None:
    olympus_home, global_store, project, thread_id, delegation_id = _setup_project_with_receipt(
        tmp_path
    )
    run_store = RunStore(tmp_path / "root_olympus.db")
    supervisor = RunSupervisor(store=run_store, workspace_root=tmp_path)

    turn_started = threading.Event()
    release_turn = threading.Event()
    order_log: list[str] = []

    class _CoordinatedZeus:
        extra_run_stores: tuple[RunStore, ...] = ()

        def send_message(self, message: str, **kwargs: Any) -> Any:
            order_log.append("user_turn_start")
            turn_started.set()
            release_turn.wait(timeout=5.0)
            wstore = GlobalStore(olympus_home / "global.db")
            u = wstore.append_zeus_message(thread_id=thread_id, role="user", content=message)
            a = wstore.append_zeus_message(
                thread_id=thread_id,
                role="assistant",
                content="已收到你的追问，马上回答。",
            )
            order_log.append("user_turn_end")

            class _Res:
                user_message = u
                assistant_message = a
                delegations: list[Any] = []
                stop_reason = "completed"
                resolved_project_id = project.project_id
                resolved_project_slug = project.slug
                routing_source = "explicit"
                routing_reason = ""

            return _Res()

        def run_readonly_completion_summary(self, **kwargs: Any) -> str:
            order_log.append("completion_report")
            return (
                "**Demo App** 已完成修复并通过 Argus 验收。\n\n"
                "![亮色总览](/api/projects/demo-app/verification-artifacts/"
                "receipts/run_demo_001/artifacts/final_light.png)"
            )

    bridge = ZeusWebBridge(
        olympus_home=olympus_home,
        workspace_root=tmp_path,
        store=run_store,
        supervisor=supervisor,
        zeus_service_factory=lambda **kw: _CoordinatedZeus(),
    )

    version_before = bridge.change_token()
    bridge.send_message(thread_id, SendZeusMessageRequest(message="刚才顺便问个问题"))
    assert turn_started.wait(timeout=3.0)

    # Enqueue completion while user turn is actively running
    accepted = bridge.enqueue_delegation_completion_report(
        AsyncDelegationCompletionEvent(
            project=project,
            delegation_id=delegation_id,
            zeus_thread_id=thread_id,
            status="completed",
            objective="修复登录页样式并完成亮暗主题验收",
            assistant_reply="已完成全部修复并截图验货",
            summary="已完成",
            merged_run_ids=("run_demo_001",),
        )
    )
    assert accepted is True
    # Duplicate enqueue must be ignored
    assert (
        bridge.enqueue_delegation_completion_report(
            AsyncDelegationCompletionEvent(
                project=project,
                delegation_id=delegation_id,
                zeus_thread_id=thread_id,
                status="completed",
                objective="修复登录页样式并完成亮暗主题验收",
                assistant_reply="已完成全部修复并截图验货",
                summary="已完成",
                merged_run_ids=("run_demo_001",),
            )
        )
        is False
    )

    # Completion report must NOT pollute user's queued_messages and must NOT interrupt user turn
    detail_while_running = bridge.get_thread_detail(thread_id)
    assert detail_while_running.queued_messages == []
    assert order_log == ["user_turn_start"]

    # Let user turn finish -> completion report runs right after
    release_turn.set()
    assert bridge.wait_for_completion_reports(thread_id=thread_id, timeout=5.0)

    assert order_log == ["user_turn_start", "user_turn_end", "completion_report"]
    msgs = global_store.list_zeus_messages(thread_id)
    # Only 2 user messages total (seed + "刚才顺便问个问题"), ZERO synthetic user message!
    user_msgs = [m for m in msgs if m.role == "user"]
    assert len(user_msgs) == 2
    assert msgs[-1].role == "assistant"
    assert msgs[-1].message_id == completion_report_message_id(delegation_id)
    assert msgs[-1].tool_trace == []
    light_url = (
        "/api/projects/demo-app/verification-artifacts/"
        "receipts/run_demo_001/artifacts/final_light.png"
    )
    dark_url = (
        "/api/projects/demo-app/verification-artifacts/"
        "receipts/run_demo_001/artifacts/final_dark.png"
    )
    assert light_url in msgs[-1].content
    assert dark_url in msgs[-1].content
    assert bridge.change_token() != version_before

    # Restarting a fresh ZeusWebBridge against the same DB must stay idempotent
    bridge2 = ZeusWebBridge(
        olympus_home=olympus_home,
        workspace_root=tmp_path,
        store=run_store,
        supervisor=supervisor,
        zeus_service_factory=lambda **kw: _CoordinatedZeus(),
    )
    assert (
        bridge2.enqueue_delegation_completion_report(
            AsyncDelegationCompletionEvent(
                project=project,
                delegation_id=delegation_id,
                zeus_thread_id=thread_id,
                status="completed",
                objective="修复登录页样式并完成亮暗主题验收",
                assistant_reply="已完成",
                summary="已完成",
                merged_run_ids=("run_demo_001",),
            )
        )
        is False
    )


def test_zeus_web_bridge_deterministic_fallback_on_llm_error_and_timeout(tmp_path: Path) -> None:
    olympus_home, global_store, project, thread_id, delegation_id = _setup_project_with_receipt(
        tmp_path,
        verdict="fail",
    )
    run_store = RunStore(tmp_path / "root_olympus.db")
    supervisor = RunSupervisor(store=run_store, workspace_root=tmp_path)

    class _ExplodingZeus:
        extra_run_stores: tuple[RunStore, ...] = ()

        def run_readonly_completion_summary(self, **kwargs: Any) -> str:
            raise RuntimeError("upstream LLM 503 unavailable")

    bridge = ZeusWebBridge(
        olympus_home=olympus_home,
        workspace_root=tmp_path,
        store=run_store,
        supervisor=supervisor,
        zeus_service_factory=lambda **kw: _ExplodingZeus(),
    )
    assert bridge.enqueue_delegation_completion_report(
        AsyncDelegationCompletionEvent(
            project=project,
            delegation_id=delegation_id,
            zeus_thread_id=thread_id,
            status="failed",
            objective="修复登录页样式并完成亮暗主题验收",
            assistant_reply="暗色模式对比度校验未通过",
            summary="校验失败",
            merged_run_ids=("run_demo_001",),
            error="contrast check failed",
        )
    )
    assert bridge.wait_for_completion_reports(thread_id=thread_id, timeout=5.0)

    msgs = global_store.list_zeus_messages(thread_id)
    assert len([m for m in msgs if m.role == "user"]) == 1
    fallback_msg = msgs[-1]
    assert fallback_msg.role == "assistant"
    assert "Demo App" in fallback_msg.content
    assert "fail" in fallback_msg.content
    assert "暗色模式下按钮对比度不足" in fallback_msg.content
    assert (
        "/api/projects/demo-app/verification-artifacts/receipts/run_demo_001/artifacts/final_light.png"
        in fallback_msg.content
    )

    # Also verify timeout cancellation on external driver falls back cleanly
    cancelled_reasons: list[str] = []

    class _HangingHandle(ActiveTurnHandle):
        @property
        def supports_steer(self) -> bool:
            return False

        def steer(self, guidance: str, *, source: str) -> bool:
            return False

        def cancel(self, *, reason: str) -> None:
            cancelled_reasons.append(reason)

    class _HangingDriver:
        name = "hanging-driver"

        def run_turn(
            self,
            request: DriverTurnRequest,
            on_handle: Any = None,
        ) -> TurnOutcome:
            if on_handle is not None:
                on_handle(_HangingHandle())
            time.sleep(3.0)
            return TurnOutcome(
                completed=True,
                stop_reason="completed",
                final_content="late",
                steps_taken=1,
            )

    del2 = global_store.create_delegation(
        DelegationRecord(
            zeus_thread_id=thread_id,
            zeus_message_id=None,
            project_id=project.project_id,
            kind="project_hermes",
            objective="超时兜底验证",
            status="completed",
            dispatched_run_ids=["run_demo_001"],
        )
    )
    bridge_timeout = ZeusWebBridge(
        olympus_home=olympus_home,
        workspace_root=tmp_path,
        store=run_store,
        supervisor=supervisor,
        completion_report_timeout_seconds=0.5,
        zeus_service_factory=lambda **kw: ZeusService(
            provider=MockLLMProvider(),
            config=ZeusConfig(olympus_home=olympus_home),
            host_driver=_HangingDriver(),  # type: ignore[arg-type]
        ),
    )
    assert bridge_timeout.enqueue_delegation_completion_report(
        AsyncDelegationCompletionEvent(
            project=project,
            delegation_id=del2.delegation_id,
            zeus_thread_id=thread_id,
            status="completed",
            objective="超时兜底验证",
            assistant_reply="已完成全部交付",
            summary="已完成",
            merged_run_ids=("run_demo_001",),
        )
    )
    assert bridge_timeout.wait_for_completion_reports(thread_id=thread_id, timeout=5.0)
    assert cancelled_reasons == ["completion_report_timeout"]
    msgs_after = global_store.list_zeus_messages(thread_id)
    assert msgs_after[-1].message_id == completion_report_message_id(del2.delegation_id)
    assert "超时兜底验证" in msgs_after[-1].content
    assert (
        "/api/projects/demo-app/verification-artifacts/receipts/run_demo_001/artifacts/final_light.png"
        in msgs_after[-1].content
    )

    # Also verify deterministic English report formatting
    en_dossier = extract_completion_dossier(
        olympus_home=olympus_home,
        project=project,
        delegation_id=del2.delegation_id,
        zeus_thread_id=thread_id,
        status="completed",
        objective="Ship dark mode polish",
        assistant_reply="Delivered dark mode polish.",
        summary="Delivered",
        merged_run_ids=("run_demo_001",),
    )
    en_report = build_deterministic_completion_report(en_dossier, locale="en")
    assert "completed." in en_report
    assert "Argus verification" in en_report


def test_sync_active_delegations_terminal_transition_triggers_completion_report(
    tmp_path: Path,
) -> None:
    olympus_home, global_store, project, thread_id, delegation_id = _setup_project_with_receipt(
        tmp_path
    )
    run_store = RunStore(tmp_path / "root_olympus.db")
    supervisor = RunSupervisor(store=run_store, workspace_root=tmp_path)

    class _SyncZeus:
        extra_run_stores: tuple[RunStore, ...] = ()

        def refresh_delegation(
            self, did: str, *, allow_llm_summary: bool = False
        ) -> dict[str, Any]:
            wstore = GlobalStore(olympus_home / "global.db")
            wstore.update_delegation(
                did,
                status="completed",
                summary="Orchestrator 全部任务与 Argus 验货完成",
            )
            return {"status": "completed"}

        def run_readonly_completion_summary(self, **kwargs: Any) -> str:
            return "后台 Orchestrator 已完工，Argus 验货通过。"

    bridge = ZeusWebBridge(
        olympus_home=olympus_home,
        workspace_root=tmp_path,
        store=run_store,
        supervisor=supervisor,
        zeus_service_factory=lambda **kw: _SyncZeus(),
    )
    changed = bridge.sync_active_delegations(force=True, allow_llm_summary=True)
    assert changed == 1
    assert bridge.wait_for_completion_reports(thread_id=thread_id, timeout=5.0)

    msgs = global_store.list_zeus_messages(thread_id)
    assert len([m for m in msgs if m.role == "user"]) == 1
    assert msgs[-1].role == "assistant"
    assert msgs[-1].message_id == completion_report_message_id(delegation_id)
    assert "Argus 验货通过" in msgs[-1].content
    assert "final_light.png" in msgs[-1].content


def test_resolve_escalation_terminal_completion_triggers_zeus_report_with_screenshots(
    tmp_path: Path,
) -> None:
    olympus_home, global_store, project, thread_id, delegation_id = _setup_project_with_receipt(
        tmp_path
    )
    global_store.update_delegation(delegation_id, status="awaiting_human")
    packet = global_store.create_escalation(
        EscalationPacket(
            delegation_id=delegation_id,
            zeus_thread_id=thread_id,
            project_id=project.project_id,
            run_id="run_demo_001",
            scope="user_inbox",
            status="awaiting_user",
            category="clarification",
            risk_tier="high",
            pause_kind=FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
            question_summary="请确认 Council 规格方案后继续交付",
            options=[
                SymmetricOption(
                    option_id="approve",
                    label="批准执行",
                    summary="按当前规格继续交付并验货",
                    failure_cost="需等待完整验货回合",
                ),
                SymmetricOption(
                    option_id="cancel",
                    label="暂不执行",
                    summary="保持现状",
                    failure_cost="本次需求不落地",
                    is_do_nothing_baseline=True,
                ),
            ],
        )
    )
    run_store = RunStore(tmp_path / "root_olympus.db")
    supervisor = RunSupervisor(store=run_store, workspace_root=tmp_path)

    def _completed_resume_bridge(
        proj: ProjectRecord,
        esc: EscalationPacket,
        ruling: Any,
    ) -> ZeusEscalationResumeResult:
        return ZeusEscalationResumeResult(
            outcome="applied",
            status="completed",
            handoff_status="dispatched",
            summary="Council 拍板后 Hermes 已完成登录页交付并通过 Argus 验收。",
            dispatched_run_ids=["run_demo_001"],
            next_escalation=None,
        )

    class _SummaryProvider(MockLLMProvider):
        def complete(
            self,
            messages: Any,
            *,
            tools: Any = None,
            temperature: float = 0.0,
            max_tokens: int | None = None,
        ) -> LLMResponse:
            return LLMResponse(
                content=(
                    "**Demo App** 经 Council 拍板后已完成全部修复，Argus 验货通过。\n\n"
                    "![亮色验货](/api/projects/demo-app/verification-artifacts/"
                    "receipts/run_demo_001/artifacts/final_light.png)"
                )
            )

    def _service_factory(**kw: Any) -> ZeusService:
        svc = ZeusService(
            provider=_SummaryProvider(),
            config=ZeusConfig(olympus_home=olympus_home),
            escalation_resume_bridge=_completed_resume_bridge,
            on_delegation_completion=kw.get("on_delegation_completion"),
        )
        svc._resolve_host_driver = lambda: None  # type: ignore[method-assign]
        return svc

    bridge = ZeusWebBridge(
        olympus_home=olympus_home,
        workspace_root=tmp_path,
        store=run_store,
        supervisor=supervisor,
        zeus_service_factory=_service_factory,
    )

    resp = bridge.resolve_escalation(
        packet.escalation_id,
        ResolveEscalationRequest(
            ruling_request_id="req_council_approve_001",
            ruling_message="批准执行",
            selected_option_id="approve",
            approve_gate=True,
        ),
    )
    assert resp.downstream_applied is True
    assert bridge.wait_for_completion_reports(thread_id=thread_id, timeout=5.0)

    msgs = global_store.list_zeus_messages(thread_id)
    assert len([m for m in msgs if m.role == "user"]) == 1
    assert msgs[-1].role == "assistant"
    assert msgs[-1].message_id == completion_report_message_id(delegation_id)
    assert "Council 拍板" in msgs[-1].content
    assert (
        "/api/projects/demo-app/verification-artifacts/"
        "receipts/run_demo_001/artifacts/final_light.png"
        in msgs[-1].content
    )
    assert (
        "/api/projects/demo-app/verification-artifacts/"
        "receipts/run_demo_001/artifacts/final_dark.png"
        in msgs[-1].content
    )

    # Idempotent replay of the exact same ruling_request_id must not create a second report
    replay = bridge.resolve_escalation(
        packet.escalation_id,
        ResolveEscalationRequest(
            ruling_request_id="req_council_approve_001",
            ruling_message="批准执行",
            selected_option_id="approve",
            approve_gate=True,
        ),
    )
    assert replay.idempotent_replay is True
    assert bridge.wait_for_completion_reports(thread_id=thread_id, timeout=5.0)
    assert len(global_store.list_zeus_messages(thread_id)) == len(msgs)


def test_resolve_escalation_retryable_failure_with_next_escalation_skips_completion_report(
    tmp_path: Path,
) -> None:
    olympus_home, global_store, project, thread_id, delegation_id = _setup_project_with_receipt(
        tmp_path,
        verdict="fail",
    )
    global_store.update_delegation(delegation_id, status="awaiting_human")
    packet = global_store.create_escalation(
        EscalationPacket(
            delegation_id=delegation_id,
            zeus_thread_id=thread_id,
            project_id=project.project_id,
            run_id="run_demo_001",
            scope="user_inbox",
            status="awaiting_user",
            category="clarification",
            risk_tier="high",
            pause_kind=FOUR_AGENT_SPEC_RULING_PAUSE_KIND,
            question_summary="请确认 Council 规格方案",
            options=[
                SymmetricOption(
                    option_id="approve",
                    label="批准执行",
                    summary="继续下发 Hermes",
                    failure_cost="可能触发重试",
                ),
            ],
        )
    )
    run_store = RunStore(tmp_path / "root_olympus.db")
    supervisor = RunSupervisor(store=run_store, workspace_root=tmp_path)

    def _retryable_failed_resume_bridge(
        proj: ProjectRecord,
        esc: EscalationPacket,
        ruling: Any,
    ) -> ZeusEscalationResumeResult:
        # Mirrors zeus_escalation_bridge.py:506 where status="failed" is retryable
        # because a follow-up retry escalation packet is attached.
        return ZeusEscalationResumeResult(
            outcome="applied",
            status="failed",
            handoff_status="failed",
            summary="Hermes handoff failed (retryable): transient transport error",
            dispatched_run_ids=["run_demo_001"],
            next_escalation={
                "category": "execution_failure",
                "risk_tier": "high",
                "pause_kind": "hermes_handoff_retry",
                "question_summary": "Hermes 交接临时失败，是否重试下发？",
                "symmetric_options": [
                    {
                        "option_id": "retry",
                        "label": "重试下发",
                        "summary": "重新将冻结规格下发给 Hermes",
                        "failure_cost": "可能再次超时",
                    },
                    {
                        "option_id": "abort",
                        "label": "中止任务",
                        "summary": "放弃本次委托",
                        "failure_cost": "变更未交付",
                        "is_do_nothing_baseline": True,
                    },
                ],
            },
        )

    def _service_factory(**kw: Any) -> ZeusService:
        svc = ZeusService(
            provider=MockLLMProvider(),
            config=ZeusConfig(olympus_home=olympus_home),
            escalation_resume_bridge=_retryable_failed_resume_bridge,
            on_delegation_completion=kw.get("on_delegation_completion"),
        )
        svc._resolve_host_driver = lambda: None  # type: ignore[method-assign]
        return svc

    bridge = ZeusWebBridge(
        olympus_home=olympus_home,
        workspace_root=tmp_path,
        store=run_store,
        supervisor=supervisor,
        zeus_service_factory=_service_factory,
    )

    resp = bridge.resolve_escalation(
        packet.escalation_id,
        ResolveEscalationRequest(
            ruling_request_id="req_council_retryable_fail",
            ruling_message="批准执行",
            selected_option_id="approve",
            approve_gate=True,
        ),
    )
    assert resp.downstream_applied is True
    assert bridge.wait_for_completion_reports(thread_id=thread_id, timeout=5.0)

    # A retry escalation must have been materialized, and NO completion report written.
    escs = global_store.list_escalations(delegation_id=delegation_id)
    assert any(e.status in ("open", "awaiting_user") for e in escs)
    msgs = global_store.list_zeus_messages(thread_id)
    assert all(m.message_id != completion_report_message_id(delegation_id) for m in msgs)
    assert len(msgs) == 1


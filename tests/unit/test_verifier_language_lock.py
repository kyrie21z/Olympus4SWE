"""Unit tests for Argus/Verifier language lock and end-to-end UI locale passthrough."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from olympus.core.contracts import (
    AcceptanceCheck,
    CheckKind,
    GoalSpec,
    RequirementItem,
    ReviewVerdict,
    TaskNode,
    TaskPlan,
)
from olympus.core.global_store import GlobalStore
from olympus.core.locale import (
    build_assistant_locale_hint,
    build_verifier_language_directive,
    detect_target_locale,
    normalize_locale,
)
from olympus.core.store import RunStore
from olympus.core.verification_contracts import (
    AcceptanceCriterion,
    AcceptanceSpec,
    HoldoutCase,
    LaunchCard,
)
from olympus.harness.driver import DriverTurnRequest, TurnOutcome
from olympus.harness.holdout_vault import HoldoutVault
from olympus.harness.verification_runner import build_verifier_prompts
from olympus.providers.types import LLMResponse, MockLLMProvider
from olympus.session.hermes import HermesConfig, HermesService
from olympus.session.runner import SessionConfig, SessionRunner
from olympus.session.worker_orchestrator import WorkerOrchestrator, WorkerOrchestratorConfig
from olympus.session.zeus import ZeusConfig, ZeusService
from olympus.stages.orchestrate import OrchestrateStage
from olympus.web.schemas import CreateRunRequest
from olympus.web.server import AriadneApp, create_fastapi_app
from olympus.web.zeus_schemas import (
    CreateZeusThreadRequest,
    ResolveEscalationRequest,
    SendZeusMessageRequest,
    SteerZeusThreadRequest,
)


def _init_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "test@olympus.local"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Olympus Test"], cwd=repo_dir, check=True)
    (repo_dir / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo_dir, check=True)


class _CapturingVerifierDriver:
    """Fake external AgentDriver capturing DriverTurnRequest prompts for assertions."""

    name = "fake_verifier"
    supports_read_only = True
    supports_mcp_servers = False

    def __init__(self, final_content: str) -> None:
        self.final_content = final_content
        self.requests: list[DriverTurnRequest] = []

    def is_available(self) -> bool:
        return True

    def run_turn(
        self,
        request: DriverTurnRequest,
        *,
        on_event: Any = None,
        on_handle: Any = None,
    ) -> TurnOutcome:
        del on_event, on_handle
        self.requests.append(request)
        return TurnOutcome(
            completed=True,
            stop_reason="completed",
            final_content=self.final_content,
            steps_taken=1,
            driver_name=self.name,
        )


def test_core_locale_normalization_and_priority() -> None:
    assert normalize_locale("zh") == "zh"
    assert normalize_locale("zh-CN") == "zh"
    assert normalize_locale("EN-us") == "en"
    assert normalize_locale("  ") is None
    assert normalize_locale("fr") is None
    assert normalize_locale(None) is None

    # Explicit locale overrides opposite-language text samples.
    assert detect_target_locale(locale="en", text_samples=["实现极简黑白卡片流"]) == "en"
    assert detect_target_locale(locale="zh", text_samples=["Implement minimal card feed"]) == "zh"

    # Automatic detection when locale is omitted.
    assert detect_target_locale(locale=None, text_samples=["REQ-1: 极简黑白卡片流浏览"]) == "zh"
    assert detect_target_locale(locale=None, text_samples=["REQ-1: Minimalist card feed"]) == "en"
    assert detect_target_locale(locale=None, text_samples=[]) == "en"

    zh_dir = build_verifier_language_directive(locale="zh", scope="independent_verifier")
    assert "LANGUAGE LOCK:" in zh_dir
    assert "Simplified Chinese (简体中文)" in zh_dir
    assert "`findings[].description`" in zh_dir
    assert "`items[].observed`" in zh_dir

    en_dir = build_verifier_language_directive(locale="en", scope="argus_reviewer")
    assert "LANGUAGE LOCK:" in en_dir
    assert "strictly in English" in en_dir
    assert "`findings[].message`" in en_dir
    assert "`repro_command`" in en_dir

    assert build_assistant_locale_hint(None) is None
    assert "Simplified Chinese" in (build_assistant_locale_hint("zh") or "")
    assert "English" in (build_assistant_locale_hint("en") or "")


def test_build_verifier_prompts_language_lock_explicit_and_autodetect(tmp_path: Path) -> None:
    en_spec = AcceptanceSpec(
        project_slug="blacknote",
        task_summary="Build monochrome card feed",
        criteria=[
            AcceptanceCriterion(
                criterion_id="REQ-1",
                title="Card feed browsing",
                description="Render card grid and open detail drawer on click.",
            )
        ],
    )
    zh_spec = AcceptanceSpec(
        project_slug="blacknote",
        task_summary="极简黑白卡片流浏览",
        criteria=[
            AcceptanceCriterion(
                criterion_id="REQ-1",
                title="极简黑白卡片流浏览",
                description="渲染卡片流，点击卡片打开详情抽屉。",
            )
        ],
    )
    artifacts_dir = tmp_path / "artifacts"

    # 1. Explicit locale="zh" wins even on English AcceptanceSpec
    sys_zh, usr_zh = build_verifier_prompts(
        project_slug="blacknote",
        run_id="run-1",
        round_index=1,
        risk_tier="standard",
        acceptance_spec=en_spec,
        launch_card=None,
        holdout_cases=[],
        artifacts_dir=artifacts_dir,
        locale="zh",
    )
    assert "Simplified Chinese (简体中文)" in sys_zh
    assert "Simplified Chinese (简体中文)" in usr_zh
    assert "`items[].observed`" in sys_zh
    assert "`findings[].remediation_hint`" in sys_zh

    # 2. Explicit locale="en" wins even on Chinese AcceptanceSpec
    sys_en, usr_en = build_verifier_prompts(
        project_slug="blacknote",
        run_id="run-2",
        round_index=1,
        risk_tier="standard",
        acceptance_spec=zh_spec,
        launch_card=None,
        holdout_cases=[],
        artifacts_dir=artifacts_dir,
        locale="en",
    )
    assert "strictly in English" in sys_en
    assert "strictly in English" in usr_en
    assert "Simplified Chinese" not in sys_en

    # 3. locale=None auto-detects Chinese from Chinese AcceptanceSpec
    sys_auto_zh, usr_auto_zh = build_verifier_prompts(
        project_slug="blacknote",
        run_id="run-3",
        round_index=1,
        risk_tier="standard",
        acceptance_spec=zh_spec,
        launch_card=None,
        holdout_cases=[],
        artifacts_dir=artifacts_dir,
    )
    assert "Simplified Chinese (简体中文)" in sys_auto_zh
    assert "Simplified Chinese (简体中文)" in usr_auto_zh

    # 4. locale=None auto-detects English from English AcceptanceSpec
    sys_auto_en, usr_auto_en = build_verifier_prompts(
        project_slug="blacknote",
        run_id="run-4",
        round_index=1,
        risk_tier="standard",
        acceptance_spec=en_spec,
        launch_card=None,
        holdout_cases=[],
        artifacts_dir=artifacts_dir,
    )
    assert "strictly in English" in sys_auto_en
    assert "strictly in English" in usr_auto_en

    # 5. locale=None with no AcceptanceSpec falls back to user_request CJK detection
    sys_req_zh, _ = build_verifier_prompts(
        project_slug="blacknote",
        run_id="run-5",
        round_index=1,
        risk_tier="standard",
        acceptance_spec=None,
        launch_card=None,
        holdout_cases=[],
        artifacts_dir=artifacts_dir,
        user_request="请帮我验证搜索栏和评论功能是否正常",
    )
    assert "Simplified Chinese (简体中文)" in sys_req_zh


def test_hermes_persists_locale_and_worker_orchestrator_passes_it_to_verifier(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    olympus_home = tmp_path / "olympus_home"
    store = RunStore(tmp_path / "state" / "olympus.db")
    provider = MockLLMProvider(
        responses=[LLMResponse(content="OK."), LLMResponse(content="已收到，准备验收。")]
    )
    hermes = HermesService(
        store=store,
        provider=provider,
        config=HermesConfig(
            workspace_root=repo,
            olympus_home=olympus_home,
            project_slug="demo-app",
            enable_worker_orchestration=False,
        ),
    )

    # Without explicit locale: thread.locale remains None and prompt has no UI LOCALE PREFERENCE
    turn_default, _ = hermes.send_message("Check status")
    assert turn_default.thread.locale is None
    assert "UI LOCALE PREFERENCE" not in provider.recorded_requests[-1][0][0].content

    # With explicit locale="zh": persisted on hermes_threads and hinted in prompt
    turn_zh, _ = hermes.send_message(
        "Run verification", thread_id=turn_default.thread.thread_id, locale="zh"
    )
    assert turn_zh.thread.locale == "zh"
    assert "UI LOCALE PREFERENCE" in provider.recorded_requests[-1][0][0].content
    reloaded = store.get_hermes_thread(turn_zh.thread.thread_id)
    assert reloaded is not None and reloaded.locale == "zh"

    # WorkerOrchestrator reads persisted thread locale even when AcceptanceSpec is English
    vault = HoldoutVault(olympus_home=olympus_home, project_slug="demo-app")
    vault.ensure_layout()
    vault.save_launch_card(LaunchCard(project_slug="demo-app", app_kind="cli"))
    vault.save_holdout_case(
        HoldoutCase(
            case_id="smoke-check",
            title="CLI smoke test",
            domain="core",
            kind="browser",
            steps=["Check output"],
        )
    )
    en_spec = AcceptanceSpec(
        project_slug="demo-app",
        task_summary="English-only spec",
        criteria=[
            AcceptanceCriterion(
                criterion_id="REQ-1",
                title="English criterion",
                description="Output must be valid.",
            )
        ],
    )
    vault.save_acceptance_spec(en_spec)

    receipt_json = json.dumps(
        {
            "summary": "已完成实测验证。",
            "items": [
                {
                    "item_id": "REQ-1",
                    "source": "acceptance_spec",
                    "title": "英文规格项",
                    "status": "unverified",
                    "evidence_ref": "",
                    "observed": "沙箱缺少运行入口。",
                    "unverified_reason": "测试替身未启动真实服务。",
                }
            ],
            "findings": [],
            "artifact_paths": [],
            "unverified_dependencies": [],
        },
        ensure_ascii=False,
    )
    fake_driver = _CapturingVerifierDriver(f"```json\n{receipt_json}\n```")

    from olympus.harness.driver import DriverRegistry

    orchestrator = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=tmp_path / "state",
        provider=provider,
        project_slug="demo-app",
        olympus_home=olympus_home,
        config=WorkerOrchestratorConfig(use_bwrap_probe=False),
        driver_registry=DriverRegistry(factories={"fake_verifier": lambda: fake_driver}),
    )
    try:
        orchestrator.run_independent_verification(
            turn_zh.thread.thread_id,
            acceptance_spec_hash=en_spec.content_hash,
            driver="fake_verifier",
        )
    finally:
        orchestrator.shutdown(wait=False)

    assert len(fake_driver.requests) == 1
    assert "Simplified Chinese (简体中文)" in fake_driver.requests[0].system_prompt
    assert "Simplified Chinese (简体中文)" in fake_driver.requests[0].user_prompt


def test_stage2_argus_single_and_global_reviewer_language_lock(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    state_dir = tmp_path / "state"
    runner = SessionRunner(
        SessionConfig(
            workspace_root=repo,
            state_dir=state_dir,
            provider="mock",
            locale="zh",
        )
    )
    store = runner.store
    run_id_zh, _, _ = runner.create_run(goal="Implement REST API endpoint")

    en_goal_spec = GoalSpec(
        goal="Implement REST API endpoint",
        requirements=[
            RequirementItem(
                id="REQ-1",
                description="Return HTTP 200 on /ping",
                acceptance_criteria=["GET /ping returns 200"],
            )
        ],
    )
    zh_goal_spec = GoalSpec(
        goal="实现极简黑白笔记卡片流",
        requirements=[
            RequirementItem(
                id="REQ-1",
                description="首页渲染极简黑白卡片流",
                acceptance_criteria=["点击卡片打开详情抽屉"],
            )
        ],
    )
    task = TaskNode(
        task_id="T1",
        title="Add endpoint",
        objective="Implement /ping",
        requirement_refs=["REQ-1"],
        write_scope=["README.md"],
        deliverables=["README.md"],
        acceptance_checks=[
            AcceptanceCheck(
                id="CHK-1",
                kind=CheckKind.INDEPENDENT_REVIEW,
                description="Independent Argus review",
            )
        ],
    )
    plan = TaskPlan(
        spec_id=en_goal_spec.spec_id,
        spec_hash=en_goal_spec.content_hash,
        tasks=[task],
    )

    verdict_json = ReviewVerdict(
        task_id="T1",
        attempt=1,
        passed=True,
        summary="实现满足规格。",
        findings=[],
    ).model_dump_json()
    global_verdict_json = ReviewVerdict(
        task_id="post-dag",
        attempt=1,
        passed=True,
        summary="整体验收通过。",
        findings=[],
    ).model_dump_json()

    stage = OrchestrateStage(
        store=store,
        provider=MockLLMProvider(),
        workspace_root=repo,
        sandbox_root=tmp_path / "sandboxes",
    )

    from olympus.harness.worktree import SandboxHandle

    sandbox = SandboxHandle(
        repo_root=repo,
        workspace_path=repo,
        base_commit="HEAD",
        is_git_worktree=False,
    )
    art_dir = tmp_path / "art"
    art_dir.mkdir()
    diff_path = art_dir / "diff.patch"
    diff_path.write_text("", encoding="utf-8")

    # 1. Single-task reviewer honors persisted session.started locale="zh" even on English GoalSpec
    driver_single_zh = _CapturingVerifierDriver(verdict_json)
    stage._run_independent_review(
        run_id=run_id_zh,
        spec=en_goal_spec,
        task=task,
        sandbox=sandbox,
        diff_text="",
        diff_path=diff_path,
        check_summary="ok",
        art_dir=art_dir,
        reviewer=(driver_single_zh, None),
    )
    assert "Simplified Chinese (简体中文)" in driver_single_zh.requests[0].system_prompt
    assert "`findings[].message`" in driver_single_zh.requests[0].system_prompt

    # 2. Global post-DAG reviewer honors persisted session.started locale="zh"
    run_dir = tmp_path / "run_dir"
    (run_dir / "accepted_overlay").mkdir(parents=True)
    driver_global_zh = _CapturingVerifierDriver(global_verdict_json)
    stage._review_composed_delivery(
        run_id=run_id_zh,
        spec=en_goal_spec,
        plan=plan,
        reviewer=(driver_global_zh, None),
        run_dir=run_dir,
        repair_round=0,
    )
    assert "Simplified Chinese (简体中文)" in driver_global_zh.requests[0].system_prompt
    assert "Simplified Chinese (简体中文)" in driver_global_zh.requests[0].user_prompt

    # 3. Without persisted locale, Chinese GoalSpec auto-detects Chinese;
    # explicit locale="en" overrides it.
    run_id_auto, _, _ = SessionRunner(
        SessionConfig(workspace_root=repo, state_dir=state_dir, provider="mock")
    ).create_run(goal="实现极简黑白笔记卡片流")

    driver_auto_zh = _CapturingVerifierDriver(verdict_json)
    stage._run_independent_review(
        run_id=run_id_auto,
        spec=zh_goal_spec,
        task=task,
        sandbox=sandbox,
        diff_text="",
        diff_path=diff_path,
        check_summary="ok",
        art_dir=art_dir,
        reviewer=(driver_auto_zh, None),
    )
    assert "Simplified Chinese (简体中文)" in driver_auto_zh.requests[0].system_prompt

    driver_override_en = _CapturingVerifierDriver(verdict_json)
    stage._run_independent_review(
        run_id=run_id_auto,
        spec=zh_goal_spec,
        task=task,
        sandbox=sandbox,
        diff_text="",
        diff_path=diff_path,
        check_summary="ok",
        art_dir=art_dir,
        reviewer=(driver_override_en, None),
        locale="en",
    )
    assert "strictly in English" in driver_override_en.requests[0].system_prompt
    assert "Simplified Chinese" not in driver_override_en.requests[0].system_prompt


def test_zeus_service_persists_locale_and_web_api_accepts_optional_locale(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    olympus_home = tmp_path / "olympus_home"
    provider = MockLLMProvider(
        responses=[LLMResponse(content="OK"), LLMResponse(content="好的")]
    )
    zeus = ZeusService(
        provider=provider,
        config=ZeusConfig(olympus_home=olympus_home, record_only=True),
    )
    gstore = GlobalStore(olympus_home / "global.db")

    t1 = zeus.send_message("Hello Zeus")
    assert gstore.get_zeus_thread(t1.thread.thread_id).locale is None
    assert "UI LOCALE PREFERENCE" not in provider.recorded_requests[-1][0][0].content

    t2 = zeus.send_message("Continue", thread_id=t1.thread.thread_id, locale="zh")
    assert gstore.get_zeus_thread(t2.thread.thread_id).locale == "zh"
    assert "UI LOCALE PREFERENCE" in provider.recorded_requests[-1][0][0].content

    # Request schema validation & backward compatibility
    assert CreateRunRequest(raw_input="hi").locale is None
    assert CreateRunRequest(raw_input="hi", locale="zh").locale == "zh"
    assert SendZeusMessageRequest(message="hi").locale is None
    assert SendZeusMessageRequest(message="hi", locale="en").locale == "en"
    assert SteerZeusThreadRequest(message="hi").locale is None
    assert SteerZeusThreadRequest(message="hi", locale="zh").locale == "zh"
    assert ResolveEscalationRequest(ruling_request_id="req-1").locale is None
    assert ResolveEscalationRequest(ruling_request_id="req-1", locale="zh").locale == "zh"
    with pytest.raises(ValidationError):
        SendZeusMessageRequest(message="hi", locale="fr")  # type: ignore[arg-type]

    # Live FastAPI endpoint check: /api/runs + /api/zeus/threads/{id}/messages
    run_store = RunStore(tmp_path / "web" / "olympus.db")
    captured_zeus_locales: list[str | None] = []

    def _zeus_factory(**kwargs: Any) -> ZeusService:
        svc = ZeusService(
            provider=MockLLMProvider(responses=[LLMResponse(content="ack")] * 4),
            config=ZeusConfig(
                olympus_home=olympus_home,
                record_only=bool(kwargs.get("record_only", True)),
            ),
        )
        orig_send = svc.send_message

        def _wrapped_send(message: str, **send_kw: Any) -> Any:
            captured_zeus_locales.append(send_kw.get("locale"))
            return orig_send(message, **send_kw)

        svc.send_message = _wrapped_send  # type: ignore[method-assign]
        return svc

    app = AriadneApp(
        store=run_store,
        workspace_root=repo,
        olympus_home=olympus_home,
        zeus_service_factory=_zeus_factory,
    )
    client = TestClient(create_fastapi_app(app))

    # Omitted locale still succeeds
    resp_compat = client.post(
        "/api/runs",
        json={
            "raw_input": "Check compatibility",
            "workflow_name": "product_blueprint",
            "provider_config": {"provider": "mock"},
        },
    )
    assert resp_compat.status_code == 200, resp_compat.text

    # Explicit locale="zh" is persisted on graph.input_recorded
    resp_zh = client.post(
        "/api/runs",
        json={
            "raw_input": "Build feature",
            "workflow_name": "product_blueprint",
            "provider_config": {"provider": "mock"},
            "locale": "zh",
        },
    )
    assert resp_zh.status_code == 200, resp_zh.text
    run_id = resp_zh.json()["run_id"]
    recorded_events = [
        ev for ev in run_store.list_events(run_id) if ev.event_type == "graph.input_recorded"
    ]
    assert recorded_events and recorded_events[-1].payload.get("locale") == "zh"

    # Invalid locale rejected cleanly
    resp_bad = client.post(
        "/api/runs",
        json={
            "raw_input": "Invalid locale",
            "provider_config": {"provider": "mock"},
            "locale": "de",
        },
    )
    assert resp_bad.status_code in (400, 422)

    # Zeus thread message endpoint accepts locale and propagates it
    created_thread = client.post("/api/zeus/threads", json={})
    assert created_thread.status_code == 200
    tid = created_thread.json()["thread"]["thread_id"]
    sent = client.post(
        f"/api/zeus/threads/{tid}/messages",
        json={"message": "测试中文透传", "record_only": True, "locale": "zh"},
    )
    assert sent.status_code == 200, sent.text
    turn_id = sent.json()["turn"]["turn_id"]
    for _ in range(50):
        status_resp = client.get(f"/api/zeus/turns/{turn_id}")
        if status_resp.status_code == 200 and status_resp.json()["turn"]["status"] != "running":
            break
    assert "zh" in captured_zeus_locales
    assert gstore.get_zeus_thread(tid).locale == "zh"

    sent_compat = client.post(
        f"/api/zeus/threads/{tid}/steer",
        json={"message": "Follow up without locale", "mode": "queue", "record_only": True},
    )
    assert sent_compat.status_code == 200, sent_compat.text


def test_mid_run_locale_switch_persists_session_locale_updated_for_stage2_argus(
    tmp_path: Path,
) -> None:
    """P1-1 regression: resuming a paused run under a new UI locale updates Argus lock."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    state_dir = tmp_path / "state"
    runner_en = SessionRunner(
        SessionConfig(
            workspace_root=repo,
            state_dir=state_dir,
            provider="mock",
            locale="en",
        )
    )
    run_id, definition, raw_input = runner_en.create_run(goal="Implement REST endpoint")
    store = runner_en.store

    # Simulate resuming/driving the same run after user switched UI locale to "zh".
    runner_zh = SessionRunner(
        SessionConfig(
            workspace_root=repo,
            state_dir=state_dir,
            provider="mock",
            locale="zh",
        )
    )
    runner_zh._drive(
        run_id=run_id,
        raw_input=raw_input,
        start_from=None,
        definition=definition,
    )
    locale_events = [
        ev for ev in store.list_events(run_id) if ev.event_type == "session.locale_updated"
    ]
    assert len(locale_events) == 1
    assert locale_events[0].payload.get("locale") == "zh"

    # Idempotency: driving again with the same locale does not emit a duplicate event.
    runner_zh._drive(
        run_id=run_id,
        raw_input=raw_input,
        start_from=None,
        definition=definition,
    )
    assert (
        len([ev for ev in store.list_events(run_id) if ev.event_type == "session.locale_updated"])
        == 1
    )

    en_goal_spec = GoalSpec(
        goal="Implement REST endpoint",
        requirements=[
            RequirementItem(
                id="REQ-1",
                description="Return HTTP 200 on /ping",
                acceptance_criteria=["GET /ping returns 200"],
            )
        ],
    )
    task = TaskNode(
        task_id="T1",
        title="Add endpoint",
        objective="Implement /ping",
        requirement_refs=["REQ-1"],
        write_scope=["README.md"],
        deliverables=["README.md"],
        acceptance_checks=[
            AcceptanceCheck(
                id="CHK-1",
                kind=CheckKind.INDEPENDENT_REVIEW,
                description="Independent Argus review",
            )
        ],
    )
    plan = TaskPlan(
        spec_id=en_goal_spec.spec_id,
        spec_hash=en_goal_spec.content_hash,
        tasks=[task],
    )
    stage = OrchestrateStage(
        store=store,
        provider=MockLLMProvider(),
        workspace_root=repo,
        sandbox_root=tmp_path / "sandboxes",
    )
    from olympus.harness.worktree import SandboxHandle

    sandbox = SandboxHandle(
        repo_root=repo,
        workspace_path=repo,
        base_commit="HEAD",
        is_git_worktree=False,
    )
    art_dir = tmp_path / "art"
    art_dir.mkdir()
    diff_path = art_dir / "diff.patch"
    diff_path.write_text("", encoding="utf-8")

    verdict_json = ReviewVerdict(
        task_id="T1", attempt=1, passed=True, summary="通过。", findings=[]
    ).model_dump_json()
    global_verdict_json = ReviewVerdict(
        task_id="post-dag", attempt=1, passed=True, summary="通过。", findings=[]
    ).model_dump_json()

    driver_single = _CapturingVerifierDriver(verdict_json)
    stage._run_independent_review(
        run_id=run_id,
        spec=en_goal_spec,
        task=task,
        sandbox=sandbox,
        diff_text="",
        diff_path=diff_path,
        check_summary="ok",
        art_dir=art_dir,
        reviewer=(driver_single, None),
    )
    assert "Simplified Chinese (简体中文)" in driver_single.requests[0].system_prompt

    run_dir = tmp_path / "run_dir"
    (run_dir / "accepted_overlay").mkdir(parents=True)
    driver_global = _CapturingVerifierDriver(global_verdict_json)
    stage._review_composed_delivery(
        run_id=run_id,
        spec=en_goal_spec,
        plan=plan,
        reviewer=(driver_global, None),
        run_dir=run_dir,
        repair_round=0,
    )
    assert "Simplified Chinese (简体中文)" in driver_global.requests[0].system_prompt


def test_live_in_flight_steer_persists_updated_zeus_thread_locale(tmp_path: Path) -> None:
    """P1-2 regression: live native steer immediately updates zeus_threads.locale."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    olympus_home = tmp_path / "olympus_home"
    run_store = RunStore(tmp_path / "web" / "olympus.db")
    app = AriadneApp(
        store=run_store,
        workspace_root=repo,
        olympus_home=olympus_home,
    )
    bridge = app.zeus_bridge
    created = bridge.create_thread(CreateZeusThreadRequest())
    tid = created.thread.thread_id
    gstore = GlobalStore(olympus_home / "global.db")
    gstore.update_zeus_thread_locale(tid, "en")
    assert gstore.get_zeus_thread(tid).locale == "en"

    class _FakeSteerHandle:
        supports_steer = True

        def __init__(self) -> None:
            self.steered_messages: list[str] = []

        def steer(self, text: str, *, source: str = "user_web") -> bool:
            del source
            self.steered_messages.append(text)
            return True

        def cancel(self, *, reason: str = "cancelled") -> None:
            del reason

    handle = _FakeSteerHandle()
    with bridge._lock:
        turn, _ = bridge._reserve_turn_locked(tid)
        bridge._active_handle_by_thread[tid] = (turn.turn_id, handle)  # type: ignore[assignment]

    resp = bridge.steer_thread(
        tid,
        SteerZeusThreadRequest(
            message="请用简体中文完成验收",
            mode="steer",
            locale="zh",
        ),
    )
    assert resp.action == "steered"
    assert handle.steered_messages == ["请用简体中文完成验收"]
    assert gstore.get_zeus_thread(tid).locale == "zh"


def test_worker_orchestrator_cjk_fallback_survives_trailing_ascii_message(
    tmp_path: Path,
) -> None:
    """Nit-2 regression: trailing 'ok' after Chinese prompt still locks Simplified Chinese."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    olympus_home = tmp_path / "olympus_home"
    store = RunStore(tmp_path / "state" / "olympus.db")
    thread = store.get_or_create_hermes_thread(workspace_root=repo)
    store.append_hermes_message(
        thread.thread_id, role="user", content="请帮我实现极简黑白卡片流并验收"
    )
    store.append_hermes_message(thread.thread_id, role="assistant", content="好的")
    store.append_hermes_message(thread.thread_id, role="user", content="ok")

    vault = HoldoutVault(olympus_home=olympus_home, project_slug="demo-cli")
    vault.ensure_layout()
    vault.save_launch_card(LaunchCard(project_slug="demo-cli", app_kind="cli"))
    vault.save_holdout_case(
        HoldoutCase(
            case_id="smoke-check",
            title="CLI smoke test",
            domain="core",
            kind="browser",
            steps=["Check output"],
        )
    )
    en_spec = AcceptanceSpec(
        project_slug="demo-cli",
        task_summary="English-only spec",
        criteria=[
            AcceptanceCriterion(
                criterion_id="REQ-1",
                title="English criterion",
                description="Output must be valid.",
            )
        ],
    )
    vault.save_acceptance_spec(en_spec)

    receipt_json = json.dumps(
        {
            "summary": "已完成验证。",
            "items": [],
            "findings": [],
            "artifact_paths": [],
            "unverified_dependencies": [],
        },
        ensure_ascii=False,
    )
    fake_driver = _CapturingVerifierDriver(f"```json\n{receipt_json}\n```")
    from olympus.harness.driver import DriverRegistry

    orchestrator = WorkerOrchestrator(
        store=store,
        workspace_root=repo,
        state_dir=tmp_path / "state",
        provider=MockLLMProvider(),
        project_slug="demo-cli",
        olympus_home=olympus_home,
        config=WorkerOrchestratorConfig(use_bwrap_probe=False),
        driver_registry=DriverRegistry(factories={"fake_verifier": lambda: fake_driver}),
    )
    try:
        orchestrator.run_independent_verification(
            thread.thread_id,
            acceptance_spec_hash=en_spec.content_hash,
            driver="fake_verifier",
        )
    finally:
        orchestrator.shutdown(wait=False)

    assert len(fake_driver.requests) == 1
    assert "Simplified Chinese (简体中文)" in fake_driver.requests[0].system_prompt

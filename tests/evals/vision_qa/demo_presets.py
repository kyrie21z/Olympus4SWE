"""Preset Highlight scripts (H1–H4) targeting the live Olympus4SWE workbench (read-only safe).

All presets follow the Content-First Pacing & Single-Frame Self-Explanatory standard:
- Pointer clicks only trigger actions and immediately park away from content (``park_cursor_xy``).
- Camera framing decouples from button/tab coordinates via ``focus_selector`` / ``focus_xy``.
- Restrained zoom ratios (1.15x–1.60x) keep full semantic subjects uncropped inside every frame.
- Core reading/playback beats are marked ``keep_realtime=True`` so idle-speedup never rushes them.
"""

from __future__ import annotations

from collections.abc import Callable

from tests.evals.vision_qa.demo_schemas import DemoScript, DemoStep

DEFAULT_BASE_URL = "http://127.0.0.1:8765"


def build_h1_council_deliberation(base_url: str = DEFAULT_BASE_URL) -> DemoScript:
    """H1: Olympus Council B1 copperplate medallions — single-click live theater auto-replay."""
    thread_url = f"{base_url.rstrip('/')}/threads/zeus-023b931fec1e?lang=zh"
    return DemoScript(
        script_id="H1_council_deliberation",
        title="多题共识讨论",
        subtitle="Olympus Council · 四席矿物铜版圆章交锋与共识收口",
        base_url=base_url,
        fps=30,
        steps=[
            DemoStep(
                action="open",
                url=thread_url,
                pause_after_ms=900,
                keep_realtime=True,
                caption="进入 Zeus 主控指挥台与 BlackNote v2 议事线程",
            ),
            DemoStep(
                action="click",
                selector='[data-testid="live-stage-floating-trigger"]',
                fallback_xy=(168.0, 85.0),
                max_drift_px=240.0,
                zoom=1.0,
                pause_after_ms=450,
                keep_realtime=True,
                caption="展开左侧实时舞台悬浮窗",
            ),
            DemoStep(
                action="click",
                selector='[data-testid="live-stage-tab-theater"]',
                fallback_xy=(58.0, 287.0),
                max_drift_px=220.0,
                zoom=1.0,
                pause_after_ms=450,
                keep_realtime=True,
                caption="切换至 Olympus Council 四席议事席",
            ),
            DemoStep(
                action="click",
                selector='[data-testid="theater-replay-btn"]',
                fallback_xy=(290.0, 339.0),
                max_drift_px=220.0,
                focus_selector=".zeus-live-stage-body",
                focus_xy=(184.0, 519.0),
                zoom=1.55,
                zoom_hold_ms=1400,
                pause_after_ms=350,
                keep_realtime=True,
                caption="触发一次重播议事，镜头平滑推近四席圆桌剧场",
            ),
            DemoStep(
                action="scroll",
                selector=".zeus-live-stage-body",
                fallback_xy=(184.0, 519.0),
                max_drift_px=220.0,
                dy=128.0,
                focus_selector=".zeus-live-stage-body",
                focus_xy=(184.0, 519.0),
                park_cursor_xy=(780.0, 480.0),
                zoom=1.60,
                zoom_hold_ms=17800,
                pause_after_ms=17800,
                keep_realtime=True,
                caption=(
                    "完整框住四席圆桌与弹出消息气泡："
                    "Captain 派发射线 → 三席接力发言 → Critic 挑刺光弧交锋"
                ),
            ),
            DemoStep(
                action="wait",
                zoom=1.0,
                pause_after_ms=1300,
                keep_realtime=True,
                caption="平滑拉回全景呈现完整议事席与主控工作台",
            ),
        ],
    )


def build_h2_execution_architecture(base_url: str = DEFAULT_BASE_URL) -> DemoScript:
    """H2: Deterministic execution — macro floating overview -> L2 strict left-to-right pan."""
    thread_url = f"{base_url.rstrip('/')}/threads/zeus-3b326ecf7393?lang=zh"
    return DemoScript(
        script_id="H2_execution_architecture",
        title="确定性执行架构",
        subtitle="Zeus → Hermes → Hephaestus → Argus · 围栏隔离与实时动作流",
        base_url=base_url,
        fps=30,
        steps=[
            DemoStep(
                action="open",
                url=thread_url,
                pause_after_ms=1000,
                keep_realtime=True,
                caption="L0 Zeus 极简主视图与左上角实时拓扑脉搏",
            ),
            DemoStep(
                action="click",
                selector='[data-testid="live-stage-floating-trigger"]',
                fallback_xy=(168.0, 85.0),
                max_drift_px=240.0,
                focus_selector=(
                    '[data-testid="zeus-live-stage-floating-host"] .zeus-live-stage-floating'
                ),
                focus_xy=(184.0, 310.0),
                park_cursor_xy=(375.0, 565.0),
                move_duration_ms=380,
                zoom=1.32,
                zoom_hold_ms=3000,
                pause_after_ms=3100,
                keep_realtime=True,
                caption="居中锁定展开的宏观悬浮窗：清晰呈现四段进度与实时动态",
            ),
            DemoStep(
                action="click",
                selector='[data-testid="live-stage-open-l2-header"]',
                fallback_xy=(273.0, 136.0),
                max_drift_px=240.0,
                park_cursor_xy=(140.0, 220.0),
                move_duration_ms=360,
                zoom=1.0,
                pause_after_ms=1000,
                keep_realtime=True,
                caption="一键下钻 L2 动态事件执行图",
            ),
            DemoStep(
                action="scroll",
                fallback_xy=(140.0, 220.0),
                dy=320.0,
                park_cursor_xy=(720.0, 128.0),
                move_duration_ms=280,
                zoom=1.0,
                pause_after_ms=1600,
                keep_realtime=True,
                caption="全景稳停建立四列拓扑整体认知：Zeus → Hermes → Hephaestus → Argus",
            ),
            DemoStep(
                action="click",
                selector='[data-testid="dynamic-execution-graph"] button:has-text("Hermes")',
                fallback_xy=(439.0, 262.0),
                max_drift_px=340.0,
                focus_selector='[data-testid="dynamic-execution-graph"] button:has-text("Hermes")',
                focus_xy=(439.0, 262.0),
                park_cursor_xy=(439.0, 420.0),
                move_duration_ms=380,
                zoom=1.36,
                zoom_hold_ms=3100,
                pause_after_ms=2800,
                keep_realtime=True,
                caption="左 · Hermes 编排总管：任务拆解与并行派工",
            ),
            DemoStep(
                action="click",
                selector=(
                    '[data-testid="dynamic-execution-graph"] '
                    'button:has-text("Finalize API perf optimization")'
                ),
                fallback_xy=(825.0, 393.0),
                max_drift_px=360.0,
                focus_selector=(
                    '[data-testid="dynamic-execution-graph"] '
                    'button:has-text("Finalize API perf optimization")'
                ),
                focus_xy=(825.0, 393.0),
                park_cursor_xy=(610.0, 440.0),
                move_duration_ms=380,
                zoom=1.38,
                zoom_hold_ms=3500,
                pause_after_ms=3200,
                keep_realtime=True,
                caption="中 · Hephaestus 多工兵并行施工：隔离 worktree 与实时动作流",
            ),
            DemoStep(
                action="click",
                selector=(
                    '[data-testid="dynamic-execution-graph"] '
                    'button:has-text("Argus 独立验货 · 第 3 轮")'
                ),
                fallback_xy=(1244.0, 275.0),
                max_drift_px=340.0,
                focus_selector=(
                    '[data-testid="dynamic-execution-graph"] '
                    'button:has-text("Argus 独立验货 · 第 3 轮")'
                ),
                focus_xy=(1244.0, 275.0),
                park_cursor_xy=(1045.0, 440.0),
                move_duration_ms=380,
                zoom=1.38,
                zoom_hold_ms=3000,
                pause_after_ms=3000,
                keep_realtime=True,
                caption="右 · Argus 独立验货与交付护栏 PASS 收口",
            ),
            DemoStep(
                action="wait",
                park_cursor_xy=(720.0, 128.0),
                zoom=1.0,
                pause_after_ms=1800,
                keep_realtime=True,
                caption="柔和拉回四列动态执行架构全景收尾",
            ),
        ],
    )


def build_h3_verification_trust(base_url: str = DEFAULT_BASE_URL) -> DemoScript:
    """H3: Argus cold-start verification — macro receipt -> full evidence modal & live gallery."""
    thread_url = f"{base_url.rstrip('/')}/threads/zeus-023b931fec1e?lang=zh"
    return DemoScript(
        script_id="H3_verification_trust",
        title="独立验货与注意力消减",
        subtitle="Argus 冷启动独立验货 · 宏观极简放心，点进详情见海量实机铁证",
        base_url=base_url,
        fps=30,
        steps=[
            DemoStep(
                action="open",
                url=thread_url,
                zoom_hold_ms=600,
                pause_after_ms=600,
                caption="L0 注意力消减主界面：只突出关键裁决与独立验货结论",
            ),
            DemoStep(
                action="scroll",
                fallback_xy=(720.0, 400.0),
                dy=592.0,
                focus_selector=".zeus-verification-receipt-card",
                focus_xy=(732.0, 376.0),
                park_cursor_xy=(1280.0, 380.0),
                zoom=1.25,
                zoom_hold_ms=3200,
                pause_after_ms=3100,
                keep_realtime=True,
                caption="宏观验收单完整居中：11/11 核心验收逐条打勾，主界面极简放心",
            ),
            DemoStep(
                action="click",
                selector='.zeus-verification-receipt-card button:has-text("查看完整验货证据包")',
                fallback_xy=(916.0, 613.0),
                max_drift_px=380.0,
                focus_selector="dialog.verification-evidence-dialog",
                focus_xy=(720.0, 450.0),
                park_cursor_xy=(1340.0, 450.0),
                zoom=1.0,
                zoom_hold_ms=900,
                pause_after_ms=1100,
                keep_realtime=True,
                caption="打开完整验货证据包：顶部展示总评结论与红黄牌复现建议",
            ),
            DemoStep(
                action="click",
                selector='dialog.verification-evidence-dialog button:has-text("验货清单")',
                fallback_xy=(978.0, 293.0),
                max_drift_px=260.0,
                focus_selector="dialog.verification-evidence-dialog",
                focus_xy=(720.0, 450.0),
                park_cursor_xy=(1340.0, 450.0),
                zoom=1.10,
                zoom_hold_ms=2700,
                pause_after_ms=2600,
                keep_realtime=True,
                caption="居中展示严密结构化验收明细：11 项需求验收通过与实跑断言逐一对应",
            ),
            DemoStep(
                action="click",
                selector='dialog.verification-evidence-dialog button:has-text("截图与日志")',
                fallback_xy=(1164.0, 293.0),
                max_drift_px=260.0,
                focus_selector="dialog.verification-evidence-dialog",
                focus_xy=(720.0, 450.0),
                park_cursor_xy=(1340.0, 450.0),
                zoom=1.10,
                zoom_hold_ms=3600,
                pause_after_ms=3500,
                keep_realtime=True,
                caption="切换截图与日志画廊：完整居中展示 27 张实机浏览器截图与 6 份脱敏日志",
            ),
            DemoStep(
                action="click",
                selector=".verification-screenshot-tile >> nth=0",
                fallback_xy=(383.0, 476.0),
                max_drift_px=360.0,
                focus_selector=".verification-screenshot-lightbox",
                focus_xy=(720.0, 450.0),
                park_cursor_xy=(1360.0, 450.0),
                zoom=1.13,
                zoom_hold_ms=2600,
                pause_after_ms=2600,
                keep_realtime=True,
                caption="高清实机运行截图灯箱：真机实跑、逐页截屏验货，严密可查证",
            ),
            DemoStep(
                action="press",
                key="Escape",
                zoom=1.0,
                zoom_hold_ms=800,
                pause_after_ms=750,
                keep_realtime=True,
                caption="轻缓收起大图灯箱回到完整验货画廊",
            ),
            DemoStep(
                action="press",
                key="Escape",
                zoom=1.0,
                zoom_hold_ms=1000,
                pause_after_ms=1100,
                keep_realtime=True,
                caption="拉回 L0 宏观验收全景，完成注意力消减与独立验货闭环",
            ),
        ],
    )


def build_h4_nyx_cross_round_evolve(base_url: str = DEFAULT_BASE_URL) -> DemoScript:
    """H4: Nyx cross-round evolving context — auto-injection -> profile/project -> lesson MD."""
    thread_url = f"{base_url.rstrip('/')}/threads/zeus-023b931fec1e?lang=zh"
    return DemoScript(
        script_id="H4_nyx_cross_round_evolve",
        title="Nyx 跨轮上下文系统",
        subtitle="下轮自动生效 · 记住用户偏好与项目背景 · 透明可读 Markdown 踩坑教训",
        base_url=base_url,
        fps=30,
        steps=[
            DemoStep(
                action="open",
                url=thread_url,
                pause_after_ms=700,
                caption="进入新一轮迭代对话线程",
            ),
            DemoStep(
                action="wait",
                focus_selector="#zeus-timeline",
                focus_xy=(720.0, 380.0),
                park_cursor_xy=(1340.0, 440.0),
                zoom=1.18,
                zoom_hold_ms=2900,
                pause_after_ms=2900,
                keep_realtime=True,
                caption="第一幕：下轮开工自动召回并标注「已参考 Nyx 上下文 · 查看便签」",
            ),
            DemoStep(
                action="click",
                selector='button:has-text("查看便签") >> nth=-1',
                fallback_xy=(521.0, 441.0),
                max_drift_px=260.0,
                focus_selector="#nyx-sticky-grid",
                focus_xy=(720.0, 560.0),
                park_cursor_xy=(1380.0, 560.0),
                zoom=1.20,
                zoom_hold_ms=3500,
                pause_after_ms=3500,
                keep_realtime=True,
                caption=(
                    "第二幕：直达 Nyx 上下文看板，个人偏好（profile.md）、交接单与项目摘要"
                    "落为可读本地 Markdown"
                ),
            ),
            DemoStep(
                action="click",
                selector='[data-nyx-tab="lessons"]',
                fallback_xy=(1119.0, 184.0),
                max_drift_px=260.0,
                focus_xy=(720.0, 525.0),
                park_cursor_xy=(1380.0, 480.0),
                zoom=1.20,
                zoom_hold_ms=2600,
                pause_after_ms=1900,
                keep_realtime=True,
                caption="切换至跨轮提炼的工程教训便签（经验便签）",
            ),
            DemoStep(
                action="click",
                selector="#nyx-sticky-grid >> text=pstack_hillclimb",
                fallback_xy=(720.0, 384.0),
                max_drift_px=360.0,
                focus_xy=(720.0, 525.0),
                park_cursor_xy=(1360.0, 450.0),
                zoom=1.20,
                zoom_hold_ms=850,
                pause_after_ms=480,
                keep_realtime=True,
                caption="点击 pstack_hillclimb 展开完整 Markdown 教训正文",
            ),
            DemoStep(
                action="wait",
                focus_selector="#nyx-note-detail-modal > div",
                focus_xy=(720.0, 450.5),
                park_cursor_xy=(1360.0, 450.0),
                zoom=1.14,
                zoom_hold_ms=2400,
                pause_after_ms=2400,
                keep_realtime=True,
                caption="第三幕：居中完整展示教训弹窗四边与本地 .md 路径",
            ),
            DemoStep(
                action="wait",
                focus_selector="#nyx-note-detail-modal > div",
                focus_xy=(720.0, 450.5),
                park_cursor_xy=(1360.0, 450.0),
                zoom=1.14,
                zoom_hold_ms=2400,
                pause_after_ms=2400,
                keep_realtime=True,
                caption="稳停 4.8s 细读教训正文（title / trigger / rule 与 source: zeus_hotpath）",
            ),
            DemoStep(
                action="press",
                key="Escape",
                focus_xy=(720.0, 525.0),
                park_cursor_xy=(1380.0, 480.0),
                zoom=1.20,
                zoom_hold_ms=950,
                pause_after_ms=900,
                keep_realtime=True,
                caption="收起教训详情弹窗，回到 Nyx 经验便签卡片总览",
            ),
            DemoStep(
                action="wait",
                focus_xy=(720.0, 525.0),
                park_cursor_xy=(1380.0, 480.0),
                zoom=1.20,
                zoom_hold_ms=950,
                pause_after_ms=800,
                keep_realtime=True,
                caption="平滑收束 Nyx 跨轮上下文演进闭环",
            ),
        ],
    )


PRESET_BUILDERS: dict[str, Callable[[str], DemoScript]] = {
    "H1_council_deliberation": build_h1_council_deliberation,
    "H2_execution_architecture": build_h2_execution_architecture,
    "H3_verification_trust": build_h3_verification_trust,
    "H4_nyx_cross_round_evolve": build_h4_nyx_cross_round_evolve,
}

PRESET_ALIASES: dict[str, str] = {
    "H3_verification_attention": "H3_verification_trust",
    "H4_nyx_context_evolve": "H4_nyx_cross_round_evolve",
}


def list_presets() -> list[dict[str, str]]:
    """Return metadata for all built-in Highlight presets."""
    out: list[dict[str, str]] = []
    for preset_id, builder in PRESET_BUILDERS.items():
        script = builder(DEFAULT_BASE_URL)
        out.append(
            {
                "id": preset_id,
                "title": script.title,
                "subtitle": script.subtitle,
                "steps": str(len(script.steps)),
            }
        )
    return out


def build_preset_script(preset_id: str, *, base_url: str = DEFAULT_BASE_URL) -> DemoScript:
    """Build one of the 4 canonical Highlight demo scripts (supports aliases)."""
    canonical = PRESET_ALIASES.get(preset_id, preset_id)
    builder = PRESET_BUILDERS.get(canonical)
    if builder is None:
        valid = ", ".join(sorted(PRESET_BUILDERS))
        raise KeyError(f"Unknown preset {preset_id!r}. Available presets: {valid}")
    return builder(base_url)

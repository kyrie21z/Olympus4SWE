"""Preset Highlight scripts (H1–H4) targeting the live Olympus4SWE workbench (read-only safe)."""

from __future__ import annotations

from collections.abc import Callable

from tests.evals.vision_qa.demo_schemas import DemoScript, DemoStep

DEFAULT_BASE_URL = "http://127.0.0.1:8765"


def build_h1_council_deliberation(base_url: str = DEFAULT_BASE_URL) -> DemoScript:
    """H1: Multi-agent council deliberation & intent alignment overview (read-only safe)."""
    return DemoScript(
        script_id="H1_council_deliberation",
        title="多体讨论与意图对齐",
        subtitle="Zeus Command · 多角色规格对齐与上下文洞察",
        base_url=base_url,
        fps=30,
        steps=[
            DemoStep(
                action="open",
                url=base_url,
                pause_after_ms=1400,
                caption="进入 Zeus · Command 指挥台全景",
            ),
            DemoStep(
                action="click",
                selector='[aria-label="Toggle sidebar"]',
                fallback_xy=(26.0, 26.0),
                max_drift_px=120.0,
                zoom=1.50,
                zoom_hold_ms=1400,
                pause_after_ms=1200,
                caption="展开左侧会话与多体讨论历史",
            ),
            DemoStep(
                action="click",
                selector='[aria-label="Toggle sidebar"]',
                fallback_xy=(26.0, 26.0),
                max_drift_px=120.0,
                zoom=1.0,
                pause_after_ms=800,
                caption="收起侧栏回到主讨论流",
            ),
            DemoStep(
                action="scroll",
                fallback_xy=(720.0, 460.0),
                dy=-420.0,
                pause_after_ms=1400,
                caption="回看多体协同对齐与方案摘要",
            ),
            DemoStep(
                action="click",
                selector='[aria-label="Open global command palette"]',
                fallback_xy=(1316.0, 26.0),
                max_drift_px=180.0,
                zoom=1.55,
                zoom_hold_ms=1600,
                pause_after_ms=1500,
                caption="唤起全局指令面板快速跳转",
            ),
            DemoStep(
                action="press",
                key="Escape",
                pause_after_ms=1100,
                caption="关闭指令面板返回主工作台",
            ),
            DemoStep(
                action="click",
                selector='[data-testid="zeus-project-rail-topbar-toggle"]',
                fallback_xy=(1406.0, 26.0),
                max_drift_px=180.0,
                zoom=1.50,
                zoom_hold_ms=1600,
                pause_after_ms=1600,
                caption="展开右侧项目状态栏核对对齐产物",
            ),
        ],
    )


def build_h2_execution_architecture(base_url: str = DEFAULT_BASE_URL) -> DemoScript:
    """H2: Execution architecture — L0 live stage capsule -> L2 Dynamic Execution Graph."""
    return DemoScript(
        script_id="H2_execution_architecture",
        title="确定性执行架构",
        subtitle="Zeus → Hermes → Hephaestus → Argus 全链路可观测拓扑",
        base_url=base_url,
        fps=30,
        steps=[
            DemoStep(
                action="open",
                url=base_url,
                pause_after_ms=1500,
                caption="L0 Zeus 指挥台：极简主视图与实时心跳胶囊",
            ),
            DemoStep(
                action="click",
                selector='[data-testid="live-stage-floating-trigger"]',
                fallback_xy=(168.0, 85.0),
                max_drift_px=240.0,
                zoom=1.55,
                zoom_hold_ms=1600,
                pause_after_ms=1500,
                caption="展开 L0 实时舞台悬浮窗：Zeus/Hermes/Hephaestus/Argus 四层脉搏",
            ),
            DemoStep(
                action="hover",
                selector='[data-testid="vertical-pulse-stage-argus"]',
                fallback_xy=(184.0, 300.0),
                max_drift_px=220.0,
                zoom=1.60,
                zoom_hold_ms=1300,
                pause_after_ms=1100,
                caption="实时脉搏直显 Argus R3 PASS 独立验货状态",
            ),
            DemoStep(
                action="click",
                selector='[data-testid="live-stage-open-l2-header"]',
                fallback_xy=(273.0, 136.0),
                max_drift_px=220.0,
                zoom=1.55,
                zoom_hold_ms=1000,
                pause_after_ms=1800,
                caption="一键深潜 L2 Dynamic Execution Graph",
            ),
            DemoStep(
                action="hover",
                selector='[data-testid="dg-plan-progress-pill"]',
                fallback_xy=(278.0, 519.0),
                max_drift_px=280.0,
                zoom=1.50,
                zoom_hold_ms=1500,
                pause_after_ms=1200,
                caption="核对 24 步执行进度与并发拓扑",
            ),
            DemoStep(
                action="click",
                selector='[data-testid="dynamic-execution-graph"] button:has-text("Hermes")',
                fallback_xy=(467.0, 666.0),
                max_drift_px=380.0,
                zoom=1.60,
                zoom_hold_ms=1800,
                pause_after_ms=1500,
                caption="点选 Hermes 编排总管节点检查派单轨迹",
            ),
            DemoStep(
                action="click",
                selector='[data-testid="dynamic-execution-graph"] button:has-text("Argus")',
                fallback_xy=(1244.0, 666.0),
                max_drift_px=420.0,
                zoom=1.65,
                zoom_hold_ms=2000,
                pause_after_ms=1600,
                caption="聚焦 Argus 独立验货 PASS 节点闭环收口",
            ),
            DemoStep(
                action="wait",
                pause_after_ms=1800,
                caption="优雅拉回全景呈现完整执行架构",
            ),
        ],
    )


def build_h3_verification_trust(base_url: str = DEFAULT_BASE_URL) -> DemoScript:
    """H3: Verification system & progressive trust — L0 attention compression -> L2 audit."""
    return DemoScript(
        script_id="H3_verification_trust",
        title="渐进式信任与独立验证",
        subtitle="L0 极简裁决入口 → L2 独立验货与事件审计深潜",
        base_url=base_url,
        fps=30,
        steps=[
            DemoStep(
                action="open",
                url=base_url,
                pause_after_ms=1400,
                caption="L0 注意力消减主界面：只暴露关键状态与裁决提示",
            ),
            DemoStep(
                action="click",
                selector='[data-testid="zeus-project-rail-topbar-toggle"]',
                fallback_xy=(1406.0, 26.0),
                max_drift_px=180.0,
                zoom=1.55,
                zoom_hold_ms=1600,
                pause_after_ms=1500,
                caption="召回右侧项目栏查看交付状态与待裁决项",
            ),
            DemoStep(
                action="click",
                selector='[data-testid="live-stage-trigger-open-l2"]',
                fallback_xy=(335.0, 85.0),
                max_drift_px=240.0,
                zoom=1.55,
                zoom_hold_ms=1200,
                pause_after_ms=1700,
                caption="深潜 L2 编排验证工作台",
            ),
            DemoStep(
                action="click",
                selector='button:has-text("Inspector")',
                fallback_xy=(201.0, 126.0),
                max_drift_px=260.0,
                zoom=1.60,
                zoom_hold_ms=1700,
                pause_after_ms=1500,
                caption="切换至 Inspector 审视节点级验收证据",
            ),
            DemoStep(
                action="click",
                selector='button:has-text("Failure review")',
                fallback_xy=(90.0, 126.0),
                max_drift_px=260.0,
                zoom=1.55,
                zoom_hold_ms=1700,
                pause_after_ms=1500,
                caption="查看异常止损与可复盘失败记录",
            ),
            DemoStep(
                action="click",
                selector='a:has-text("Event browser")',
                fallback_xy=(1354.0, 81.0),
                max_drift_px=260.0,
                zoom=1.60,
                zoom_hold_ms=1800,
                pause_after_ms=1800,
                caption="进入只读事件浏览器追溯全量事实日志",
            ),
            DemoStep(
                action="wait",
                pause_after_ms=1400,
                caption="拉回全景确认零黑盒可追溯验证闭环",
            ),
        ],
    )


def build_h4_nyx_cross_round_evolve(base_url: str = DEFAULT_BASE_URL) -> DemoScript:
    """H4: Cross-round evolving context system & multi-turn continuity."""
    return DemoScript(
        script_id="H4_nyx_cross_round_evolve",
        title="跨轮进化上下文系统",
        subtitle="跨轮事实沉淀 · 持续迭代不丢失项目边界与工程经验",
        base_url=base_url,
        fps=30,
        steps=[
            DemoStep(
                action="open",
                url=base_url,
                pause_after_ms=1400,
                caption="多轮演进主对话流与项目上下文挂载",
            ),
            DemoStep(
                action="scroll",
                fallback_xy=(720.0, 460.0),
                dy=-520.0,
                pause_after_ms=1400,
                caption="回溯跨轮交付与基准测试演进记录",
            ),
            DemoStep(
                action="click",
                selector='[data-testid="zeus-project-rail-topbar-toggle"]',
                fallback_xy=(1406.0, 26.0),
                max_drift_px=180.0,
                zoom=1.55,
                zoom_hold_ms=1600,
                pause_after_ms=1400,
                caption="查看项目上下文面板与跨轮资产沉淀",
            ),
            DemoStep(
                action="click",
                selector='[data-testid="live-stage-trigger-open-l2"]',
                fallback_xy=(335.0, 85.0),
                max_drift_px=240.0,
                zoom=1.55,
                zoom_hold_ms=1300,
                pause_after_ms=1700,
                caption="进入 L2 核验多轮演化执行分析",
            ),
            DemoStep(
                action="click",
                selector='a:has-text("Execution analysis")',
                fallback_xy=(1237.0, 81.0),
                max_drift_px=260.0,
                zoom=1.60,
                zoom_hold_ms=1800,
                pause_after_ms=1800,
                caption="审视跨轮耗时、迭代轮次与收敛分析",
            ),
            DemoStep(
                action="wait",
                pause_after_ms=1500,
                caption="拉回全景收束跨轮上下文演进闭环",
            ),
        ],
    )


PRESET_BUILDERS: dict[str, Callable[[str], DemoScript]] = {
    "H1_council_deliberation": build_h1_council_deliberation,
    "H2_execution_architecture": build_h2_execution_architecture,
    "H3_verification_trust": build_h3_verification_trust,
    "H4_nyx_cross_round_evolve": build_h4_nyx_cross_round_evolve,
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
    """Build one of the 4 canonical Highlight demo scripts."""
    builder = PRESET_BUILDERS.get(preset_id)
    if builder is None:
        valid = ", ".join(sorted(PRESET_BUILDERS))
        raise KeyError(f"Unknown preset {preset_id!r}. Available presets: {valid}")
    return builder(base_url)

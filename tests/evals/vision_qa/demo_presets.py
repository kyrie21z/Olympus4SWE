"""Preset Highlight scripts (H1–H4) targeting the live Olympus4SWE workbench (read-only safe)."""

from __future__ import annotations

from collections.abc import Callable

from tests.evals.vision_qa.demo_schemas import DemoScript, DemoStep

DEFAULT_BASE_URL = "http://127.0.0.1:8765"


def build_h1_council_deliberation(base_url: str = DEFAULT_BASE_URL) -> DemoScript:
    """H1: Olympus Council B1 copperplate medallions multi-seat deliberation & consensus."""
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
                pause_after_ms=1200,
                caption="进入 Zeus 主控指挥台与 BlackNote v2 议事线程",
            ),
            DemoStep(
                action="click",
                selector='[data-testid="live-stage-floating-trigger"]',
                fallback_xy=(168.0, 85.0),
                max_drift_px=240.0,
                zoom=1.45,
                zoom_hold_ms=1100,
                pause_after_ms=900,
                caption="展开左侧实时舞台悬浮窗",
            ),
            DemoStep(
                action="click",
                selector='[data-testid="live-stage-tab-theater"]',
                fallback_xy=(58.0, 287.0),
                max_drift_px=220.0,
                zoom=1.75,
                zoom_hold_ms=1600,
                pause_after_ms=1100,
                caption="切换至 Olympus Council 四席矿物铜版圆章议事席",
            ),
            DemoStep(
                action="click",
                selector='[data-testid="theater-replay-btn"]',
                fallback_xy=(290.0, 339.0),
                max_drift_px=220.0,
                zoom=1.85,
                zoom_hold_ms=1800,
                pause_after_ms=1300,
                caption="重播四席交锋：Captain 主持派题，三席依次接力",
            ),
            DemoStep(
                action="click",
                selector='[data-testid="zeus-live-stage-floating-host"] button:has-text("下一句")',
                fallback_xy=(102.0, 412.0),
                max_drift_px=240.0,
                zoom=1.90,
                zoom_hold_ms=1500,
                pause_after_ms=1200,
                caption="Researcher 与 Critic 围绕关键边界展开反共识挑刺",
            ),
            DemoStep(
                action="click",
                selector='[data-testid="zeus-live-stage-floating-host"] button:has-text("下一句")',
                fallback_xy=(102.0, 412.0),
                max_drift_px=240.0,
                zoom=1.90,
                zoom_hold_ms=1500,
                pause_after_ms=1200,
                caption="Logician 核查规格约束并收敛分歧",
            ),
            DemoStep(
                action="click",
                selector=(
                    '[data-testid="zeus-live-stage-floating-host"] button:has-text("展开全部")'
                ),
                fallback_xy=(176.0, 412.0),
                max_drift_px=240.0,
                zoom=1.75,
                zoom_hold_ms=1700,
                pause_after_ms=1400,
                caption="四席议事收敛 R2/2，形成可冻结规格共识",
            ),
            DemoStep(
                action="wait",
                pause_after_ms=1300,
                caption="平滑拉回全景呈现完整议事席与主控工作台",
            ),
        ],
    )


def build_h2_execution_architecture(base_url: str = DEFAULT_BASE_URL) -> DemoScript:
    """H2: Execution architecture — L0 live stage pulse -> L2 4-column topology & fences."""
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
                pause_after_ms=1300,
                caption="L0 Zeus 极简主视图与实时脉搏胶囊",
            ),
            DemoStep(
                action="click",
                selector='[data-testid="live-stage-floating-trigger"]',
                fallback_xy=(168.0, 85.0),
                max_drift_px=240.0,
                zoom=1.50,
                zoom_hold_ms=1300,
                pause_after_ms=1100,
                caption="展开 L0 实时舞台：四实体分层脉搏总览",
            ),
            DemoStep(
                action="click",
                selector='[data-testid="live-stage-open-l2-header"]',
                fallback_xy=(273.0, 136.0),
                max_drift_px=240.0,
                zoom=1.45,
                zoom_hold_ms=900,
                pause_after_ms=1600,
                caption="一键深潜 L2 动态事件执行图",
            ),
            DemoStep(
                action="scroll",
                fallback_xy=(720.0, 560.0),
                dy=260.0,
                pause_after_ms=900,
                caption="完整呈现四列执行拓扑：Zeus → Hermes → Hephaestus → Argus",
            ),
            DemoStep(
                action="click",
                selector='[data-testid="dynamic-execution-graph"] button:has-text("Hermes")',
                fallback_xy=(439.0, 580.0),
                max_drift_px=380.0,
                zoom=1.55,
                zoom_hold_ms=1500,
                pause_after_ms=1200,
                caption="聚焦 Hermes 总管编排轨迹与并行拆解派工",
            ),
            DemoStep(
                action="click",
                selector='[data-testid="dynamic-execution-graph"] button:has-text("builder")',
                fallback_xy=(825.0, 451.0),
                max_drift_px=420.0,
                zoom=1.60,
                zoom_hold_ms=1700,
                pause_after_ms=1300,
                caption="检视 Hephaestus 隔离 worktree 与 write_scope 实时动作流",
            ),
            DemoStep(
                action="click",
                selector='[data-testid="dynamic-execution-graph"] button:has-text("Argus")',
                fallback_xy=(1244.0, 593.0),
                max_drift_px=420.0,
                zoom=1.65,
                zoom_hold_ms=1800,
                pause_after_ms=1400,
                caption="聚焦 Argus 独立验货与 DiffGate 交付护栏 PASS 收口",
            ),
            DemoStep(
                action="wait",
                pause_after_ms=1400,
                caption="优雅拉回全景呈现四列动态执行架构",
            ),
        ],
    )


def build_h3_verification_trust(base_url: str = DEFAULT_BASE_URL) -> DemoScript:
    """H3: Argus cold-start independent verification, gallery & L0 attention compression."""
    thread_url = f"{base_url.rstrip('/')}/threads/zeus-023b931fec1e?lang=zh"
    return DemoScript(
        script_id="H3_verification_trust",
        title="独立验货与注意力消减",
        subtitle="Argus 冷启动独立验货 · 红黄绿灯裁决、证据画廊与 L0 极简拍板",
        base_url=base_url,
        fps=30,
        steps=[
            DemoStep(
                action="open",
                url=thread_url,
                pause_after_ms=1200,
                caption="L0 注意力消减主界面：只突出关键裁决与验货结论",
            ),
            DemoStep(
                action="scroll",
                fallback_xy=(720.0, 480.0),
                dy=640.0,
                pause_after_ms=1000,
                caption="滚动聚焦 Argus 独立验货回执卡与逐条验收清单",
            ),
            DemoStep(
                action="click",
                selector='.zeus-verification-receipt-card button:has-text("展开全部")',
                fallback_xy=(732.0, 570.0),
                max_drift_px=340.0,
                zoom=1.50,
                zoom_hold_ms=1400,
                pause_after_ms=1000,
                caption="展开全部 11/11 逐条实测验收清单与黄牌建议",
            ),
            DemoStep(
                action="scroll",
                fallback_xy=(720.0, 500.0),
                dy=260.0,
                pause_after_ms=700,
                caption="定位完整验货证据包入口",
            ),
            DemoStep(
                action="click",
                selector='.zeus-verification-receipt-card button:has-text("查看完整验货证据包")',
                fallback_xy=(916.0, 560.0),
                max_drift_px=360.0,
                zoom=1.45,
                zoom_hold_ms=1500,
                pause_after_ms=1300,
                caption="打开 L1 完整验货证据包：11/11 通过、红牌 0、黄牌 2",
            ),
            DemoStep(
                action="click",
                selector='button:has-text("截图与日志")',
                fallback_xy=(1164.0, 293.0),
                max_drift_px=260.0,
                zoom=1.55,
                zoom_hold_ms=2000,
                pause_after_ms=1500,
                caption="切换至真实截图画廊（27 张实机多端截图证据）",
            ),
            DemoStep(
                action="press",
                key="Escape",
                pause_after_ms=900,
                caption="收起证据包返回 L0 主对话面",
            ),
            DemoStep(
                action="click",
                selector='button:has-text("展开处理")',
                fallback_xy=(1047.0, 740.0),
                max_drift_px=260.0,
                zoom=1.55,
                zoom_hold_ms=1800,
                pause_after_ms=1500,
                caption="展开 L0 极简人工裁决卡：一键结构化拍板与成本提示",
            ),
            DemoStep(
                action="wait",
                pause_after_ms=1200,
                caption="拉回全景收束独立验货与渐进式信任闭环",
            ),
        ],
    )


def build_h4_nyx_cross_round_evolve(base_url: str = DEFAULT_BASE_URL) -> DemoScript:
    """H4: Nyx cross-round evolving context system — extraction & next-round injection."""
    thread_url = f"{base_url.rstrip('/')}/threads/zeus-023b931fec1e?lang=zh"
    return DemoScript(
        script_id="H4_nyx_cross_round_evolve",
        title="Nyx 跨轮上下文系统",
        subtitle="跨轮自动提炼工程教训 · 下一轮迭代自动注入生效闭环",
        base_url=base_url,
        fps=30,
        steps=[
            DemoStep(
                action="open",
                url=thread_url,
                pause_after_ms=1300,
                caption="下一轮迭代中自动命中并标注「已参考 Nyx 上下文」",
            ),
            DemoStep(
                action="click",
                selector='button:has-text("查看便签") >> nth=-1',
                fallback_xy=(521.0, 441.0),
                max_drift_px=260.0,
                zoom=1.55,
                zoom_hold_ms=1100,
                pause_after_ms=1400,
                caption="点击上下文溯源入口直达 Nyx 上下文看板",
            ),
            DemoStep(
                action="click",
                selector='[data-nyx-tab="lessons"]',
                fallback_xy=(1119.0, 184.0),
                max_drift_px=260.0,
                zoom=1.55,
                zoom_hold_ms=1600,
                pause_after_ms=1300,
                caption="切换至跨轮提炼的活跃工程教训与偏好规则",
            ),
            DemoStep(
                action="click",
                selector='#nyx-sticky-grid >> text=pstack_hillclimb',
                fallback_xy=(720.0, 384.0),
                max_drift_px=340.0,
                zoom=1.60,
                zoom_hold_ms=2000,
                pause_after_ms=1500,
                caption="检视结构化触发条件与自动注入规则（source: zeus_hotpath）",
            ),
            DemoStep(
                action="press",
                key="Escape",
                pause_after_ms=900,
                caption="关闭详情卡返回上下文看板",
            ),
            DemoStep(
                action="click",
                selector='[data-nyx-tab="history"]',
                fallback_xy=(1215.0, 184.0),
                max_drift_px=260.0,
                zoom=1.55,
                zoom_hold_ms=1700,
                pause_after_ms=1400,
                caption="查看裁决覆写自动整理记录，完成跨轮演进闭环",
            ),
            DemoStep(
                action="wait",
                pause_after_ms=1300,
                caption="拉回全景呈现 Nyx 跨轮上下文演进体系",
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

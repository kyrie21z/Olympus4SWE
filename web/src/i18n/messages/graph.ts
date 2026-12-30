/** Copy for the graph surface. Chinese keys map to EN; English keys map to ZH. */
export const EN: Record<string, string> = {
  // canvas viewport controls
  "画布视图控制": "Canvas view controls",
  "缩小": "Zoom out",
  "放大": "Zoom in",
  "适应画布": "Fit to canvas",
  "重置 100%": "Reset to 100%",

  // graph host error boundary (retry action added upstream in PR 179)
  "重试加载": "Retry loading",

  // DAG island fallbacks
  "任务依赖有向无环图": "Task dependency DAG",
  "当前运行尚未生成任务 DAG": "This run has not produced a task DAG yet",

  // DAG node pills and accessibility labels (lib/graphProps.ts)
  "依赖受阻": "Dependency blocked",
  "重试中": "Retrying",
  "⚠ 风险": "⚠ Risk",
  "任务 {taskId} {detail}": "Task {taskId} {detail}",
  "，": ", ",

  // L2 Wave-Based Dynamic Execution Graph
  "主控上下文": "Orchestration context",
  "点击查看主控详情": "Click to inspect master details",
  "正在查看主控白盒": "Inspecting master white-box",
  "波次执行拓扑": "Wave execution topology",
  "实线波次事实 · 虚线计划与必过护栏": "Solid live waves · dashed plan & tail fences",
  "规格前置 / Council": "Pre-flight Spec / Council",
  "前置探索 / 规格": "Discovery / Spec",
  "施工波次 {n}": "Wave {n}",
  "并发 {n}": "{n} parallel",
  "派工施工": "Dispatch",
  "下一波次": "Next wave",
  "红牌返工": "Rework",
  "后续修复": "Follow-up fix",
  "复验": "Re-verify",
  "定点修复": "Targeted fix",
  "返工修复 · R{from}→R{to}": "Fix Wave · R{from}→R{to}",
  "返工修复 · R{from}": "Fix Wave · R{from}",
  "Argus · 独立验货": "Argus · Verify",
  "PASS 收束": "PASS converged",
  "红牌打回": "Blocking fail",
  "验货中": "Verifying",
  "待派工计划": "Planned steps",
  "计划波次 {n}": "Planned Wave {n}",
  "必过护栏 · 验货与交付": "Required Fences",
  "{n} 道": "{n} gates",
  "等待 Hermes 派发首个施工波次…": "Waiting for Hermes to dispatch the first wave…",
};

export const ZH: Record<string, string> = {};

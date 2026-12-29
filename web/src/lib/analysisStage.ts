const ANALYSIS_ROLES = new Map<string, string>([
  ["align", "需求"],
  ["council", "需求"],
  ["prometheus", "需求"],
  ["design", "设计"],
  ["athena", "设计"],
  ["metis", "设计"],
  ["orchestrate", "编排"],
  ["chronos", "编排"],
  ["planner", "编排"],
  ["hephaestus", "执行"],
  ["builder", "执行"],
  ["worker", "执行"],
  ["argus", "审查与验收"],
  ["momus", "审查与验收"],
  ["reviewer", "审查与验收"],
  ["zeus", "Zeus 派单/裁决"],
  ["hermes", "Hermes 编排总管"],
  ["hermes_worker", "Hephaestus 编码工兵"],
  ["hermes_verifier", "Argus 独立验货"],
  ["verifier", "Argus 独立验货"],
  ["nyx", "Nyx 上下文"],
]);

export function classifyAnalysisStage(
  role: string | undefined,
  suffix: string | undefined,
  repair = false,
): string {
  if (repair) return "交付修复";
  if (role === "hermes_worker" && suffix === "verifier") return "Argus 独立验货";
  return (role && ANALYSIS_ROLES.get(role)) || "未归类";
}

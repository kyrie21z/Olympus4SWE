/**
 * Copy for the inspector surface (`components/InspectorDock.tsx`).
 *
 * Keys are the *source* copy: this surface is authored in Chinese, so every key
 * lives in `EN`. A Chinese key resolves to itself in the zh locale, so no `ZH`
 * entry is required for it — `ZH` only carries English-sourced copy that needs a
 * Chinese rendering.
 */
export const EN: Record<string, string> = {
  // shell / tabs
  "概览": "Overview",
  "产物与审查": "Artifacts & review",
  "事件日志": "Event log",
  "任务详情视图切换": "Task detail view switcher",
  "检查器": "Inspector",
  "任务检查器": "Task inspector",
  "收起检查器": "Collapse inspector",
  "节点执行详情": "Node execution details",
  "点击工作流或任务节点以查看事件与产物":
    "Select a workflow or task node to see its events and artifacts",

  // live progress
  "实时执行": "Live run",
  "最近执行": "Last run",
  "驱动": "Driver",
  "当前工具": "Current tool",
  "成功": "OK",
  "出错": "Error",
  "已拦截": "Blocked",
  "调用重试记录": "Call retry log",
  "重试成功，调用已恢复": "Retry succeeded — the call recovered",
  "本次自动重试失败": "This automatic retry failed",
  "暂无事件": "No events yet",

  // task body
  "查看 {taskId} 的处理操作": "View how to handle {taskId}",
  "依赖任务 {taskId} 受阻：{detail}": "Dependency {taskId} is blocked: {detail}",
  "执行概览": "Execution overview",
  "任务目标": "Objective",
  "执行者": "Executor",
  "角色 / 类型": "Role / kind",
  "交付物": "Deliverables",
  "前置任务": "Dependencies",
  "写入范围": "Write scope",
  "（只读）": "(read-only)",
  "诊断": "Diagnostics",
  "归因": "Attribution",
  "未验证 · 人工接受：{reason}": "Unverified · human-accepted: {reason}",
  "单任务命令门禁已通过，独立审查已延后至 Post-DAG 全局交付复核。":
    "The per-task command gate passed; independent review was deferred to the Post-DAG delivery review.",
  "0-Token 逃生舱预检拦截（累计 {count} 次）":
    "0-Token escape-hatch preflight blocks ({count} total)",
  "验收检查": "Acceptance checks",
  "（暂无验收检查）": "(no acceptance checks yet)",

  // task dock badges / subpane
  "尝试 {attempt} / {max}": "Attempt {attempt} / {max}",
  "审查 {round} 轮": "Review round {round}",
  "延后至 Post-DAG": "Deferred to Post-DAG",
  "逃生舱拦截 ×{count}": "Escape-hatch blocks ×{count}",
  "角色 {role}": "Role {role}",
  "类型 {kind}": "Kind {kind}",
  "{taskId} · 沙盒终端": "{taskId} · Sandbox terminal",
  "该任务尚未执行工具调用": "This task has not made any tool call yet",

  // workflow node dock
  "路由分叉": "Routing fork",
  "直连节点": "Direct node",
  "最大访问 {count}": "Max visits {count}",
  "失败 → {target}": "On failure → {target}",
  "节点定义": "Node definition",
  "节点状态": "Node status",
  "入边": "Incoming edges",
  "（起始节点）": "(start node)",
  "出边": "Outgoing edges",
  "（条件）": " (conditional)",
  "（终点）": "(terminal)",
  "节点事件": "Node events",
  "节点动态": "Node activity",
  "该节点暂无事件": "No events for this node yet",
  "该节点暂无动态": "No activity for this node yet",
  "底层图定义与原始事件": "Graph definition & raw metadata",

  // Humanized workflow inspector roles, phases & summaries
  "队长": "Captain",
  "逻辑师": "Logician",
  "反方审查": "Contrarian",
  "调研员": "Researcher",
  "产品评审": "Product",
  "工程评审": "Engineering",
  "QA 验收": "QA",
  "架构师": "Architect",
  "人工": "Human",
  "编排引擎": "Engine",
  "协作成员": "Agent",
  "拆解": "decompose",
  "调查": "investigate",
  "同伴互审": "peer debate",
  "综合定稿": "synthesize",
  "交叉评审": "critique",
  "评审": "review",
  "对齐": "align",
  "架构设计": "design",
  "任务规划": "plan",
  "澄清": "clarify",
  "开始分析": "analysis started",
  "完成分析": "analysis completed",
  "{who} · 第 {round} 轮开始{action}": "{who} · Round {round} started ({action})",
  "{who} · 第 {round} 轮{action}": "{who} · Round {round} ({action})",
  "{who} · 开始{action}": "{who} · started {action}",
  "{who} · {action}": "{who} · {action}",
  "多体讨论 · 第 {round} 轮开始": "Deliberation · Round {round} started",
  "多体讨论开始": "Deliberation started",
  "多体讨论 · 第 {round} 轮完成": "Deliberation · Round {round} completed",
  "多体讨论完成": "Deliberation completed",
  "多体讨论 · 第 {round} 轮异常": "Deliberation · Round {round} failed",
  "多体讨论异常": "Deliberation failed",
  "人工 · 补充评审意见": "Human · added review feedback",
  "需求规格已更新（GoalSpec v{ver}）": "GoalSpec v{ver} saved",
  "需求规格已更新（GoalSpec）": "GoalSpec saved",
  "需求对齐已收敛": "Requirements alignment converged",
  "人工 · 提交澄清回答": "Human · submitted clarifications",
  "人工 · 补充规格约束": "Human · added spec constraints",
  "按澄清重新合成 GoalSpec": "GoalSpec re-synthesized from clarifications",
  "架构规格已更新（DesignSpec）": "DesignSpec saved",
  "任务计划已更新（TaskPlan）": "TaskPlan saved",
  "人工 · 已记录审批结论": "Human · recorded approval decision",
  "完成需求输入分级": "Input triage completed",
  "进入节点 · {node}": "Entered node · {node}",
  "节点开始执行": "Node started",
  "节点完成 · {node}": "Finished node · {node}",
  "节点执行完成": "Node completed",
  "节点暂停，等待人工确认": "Paused awaiting human review",
  "流转至 {target}": "Routed to {target}",
  "工作流路由推进": "Workflow routed",
  "节点执行中断": "Node execution interrupted",
  "工作流开始执行": "Workflow started",
  "工作流执行完成": "Workflow finished",
  "运行状态更新 · {status}": "Run status · {status}",
  "运行状态已更新": "Run status updated",
  "创建编排运行": "Run created",
  "运行已暂停": "Run paused",
  "运行已恢复": "Run resumed",
  "已创建": "Created",
  "需求对齐中": "Aligning",
  "架构设计中": "Designing",
  "任务拆解中": "Planning",
  "执行中": "Running",
  "验收中": "Verifying",
  "待人工确认": "Awaiting human",
  "已暂停": "Paused",
  "已完成": "Completed",
  "执行失败": "Failed",
  "已取消": "Cancelled",
  "运行事件": "Run event",
  "第 {round} 轮": "Round {round}",
  "耗时 {duration}": "Elapsed {duration}",
  "{count} 条动态": "{count} events",
  "已完成{label}，GoalSpec v{ver} 已就绪（{reqs} 条需求，{blockers} 项待拍板）":
    "{label} complete — GoalSpec v{ver} ready ({reqs} requirements, {blockers} blockers pending).",
  "已完成{label}，GoalSpec v{ver} 已就绪（{reqs} 条需求）":
    "{label} complete — GoalSpec v{ver} ready ({reqs} requirements).",
  "正在执行{label}，多角色并行梳理需求与边界…":
    "Running {label} — agents are aligning requirements and boundaries…",
  "GoalSpec v{ver} 等待审阅，尚有 {blockers} 项待拍板":
    "GoalSpec v{ver} is ready for review with {blockers} blockers remaining.",
  "GoalSpec v{ver} 已生成，等待人工确认":
    "GoalSpec v{ver} is ready for human approval.",
  "已完成{label}，DesignSpec v{ver} 已就绪（{modules} 个模块）":
    "{label} complete — DesignSpec v{ver} ready ({modules} modules).",
  "正在执行{label}，持续完善架构与模块契约…":
    "Running {label} — refining architecture and module contracts…",
  "DesignSpec v{ver} 已生成（{modules} 个模块），等待人工确认":
    "DesignSpec v{ver} ready ({modules} modules) — awaiting human confirmation.",
  "查看 DesignSpec": "View DesignSpec",
  "任务计划已生成（共 {count} 项任务）": "TaskPlan ready ({count} tasks).",
  "查看任务计划": "View TaskPlan",
  "已完成需求输入分级：{maturity}": "Input triage completed: {maturity}.",
  "已完成「{label}」阶段": "Completed \"{label}\".",
  "正在执行「{label}」阶段…": "Running \"{label}\"…",
  "「{label}」执行中断，请查看下方错误详情": "\"{label}\" failed — see details below.",
  "「{label}」等待人工确认后继续推进": "\"{label}\" is waiting for human confirmation.",
  "「{label}」尚未开始，等待前置步骤完成": "\"{label}\" has not started yet.",

  // delivery evidence dock
  "{id} · 条件 {index}": "{id} · Criterion {index}",
  "证据引用": "Evidence reference",
  "验收条件": "Acceptance criterion",
  "交付版本": "Delivery version",
  "#{seq} · 退出码 {code}": "#{seq} · exit code {code}",
  "执行记录": "Execution record",
  "执行日志": "Execution log",
  "打开完整日志": "Open full log",

  // product artifacts
  "读取产物失败": "Failed to read the artifact",
  "正在读取产物…": "Reading artifact…",
  "（空文件）": "(empty file)",
  "实机首页截图 (home.png)": "Product home screenshot (home.png)",
  "当前轮次截图已被新一轮验证更新，等待最新验收结果同步。":
    "This round's screenshot was replaced by a newer verification round; waiting for the latest result to sync.",
  "在新标签页打开原图": "Open the original image in a new tab",

  // product verification dock
  "实机交付验收 · Product E2E": "Product verification · Product E2E",
  "实机验证摘要": "Product verification summary",
  "结论": "Verdict",
  "通过": "Passed",
  "未通过": "Not passed",
  "记录事件": "Event",
  "检查数": "Checks",
  "产物目录": "Output directory",
  "启动入口": "Entrypoint",
  "启动命令": "Launch command",
  "Windows 启动命令": "Windows launch command",
  "打开完整启动日志": "Open full boot log",
  "打开完整验证报告": "Open full verification report",
  "Argus 全局交付复核": "Argus global delivery review",
  "✕ 未通过": "✕ Not passed",
  "摘要": "Summary",
  "（无摘要）": "(no summary)",
  "Post-DAG 轮次历史": "Post-DAG round history",

  // Diagnostic copy generated by the backend (`web/projection.py`). Rendered
  // through `t()` so unknown/new backend sentences fall back to the original text.
  "全部检查通过": "All checks passed",
  "已冻结（未启动代码执行）": "Frozen (code execution not started)",
  "就绪待调度": "Ready to schedule",
  "正在执行": "Running",
  "正在验收": "Verifying",
  "等待执行": "Waiting to execute",
  "Argus 冷启动独立复核通过": "Argus cold-start independent review passed",
  "无阻塞前置依赖，等待调度器认领执行":
    "No blocking dependencies — waiting for the scheduler to claim it",
  "调度器已认领任务": "Claimed by the scheduler",
  "等待前置产物解锁": "Waiting for upstream artifacts to unlock",
  "✓ 已冻结于 TaskPlan": "✓ Frozen in the TaskPlan",
  "当前工作流止步于计划阶段，未启动代码执行":
    "This workflow stops at the plan stage; code execution has not started",
  "◷ 无前置依赖阻塞，等待调度器认领":
    "◷ No blocking dependencies — waiting for the scheduler",
  "◷ 等待执行": "◷ Waiting to execute",
  "◷ 任务已就绪，等待调度器认领": "◷ Task is ready — waiting for the scheduler",
  "执行中，等待命令门禁输出…": "Running — waiting for the command gate output…",
  "⚠ 未验证 · 人工接受风险放行": "⚠ Unverified · released with accepted risk",
};

export const ZH: Record<string, string> = {
  // Shared status words that reach this surface from `lib/labels.ts` are already
  // covered by `messages/common.ts`; the inspector's own source copy is Chinese,
  // so it needs no zh-side entry.
};

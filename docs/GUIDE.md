# Olympus4SWE `v0.5.0` 技术手册与工程详情

本手册承接根目录 [README.md](../README.md) 下沉的工程细节，供技术评审专家与开发者按需查阅：产品定位对比、核心角色与多项目并发边界、CLI 与可选配置、`v0.5.0`（含 `v0.4.1` / `v0.4.2`）实机验收明细、7 条 CI 机械架构不变量以及仓库结构与本地校验命令。

---

## 1. 产品定位对比：与单体 Coding Agent、多 Agent 编排框架的区别

| 对比维度 | 单体 Coding Agent *(Pi / Codex / Claude Code 等)* | 通用多 Agent 编排框架 *(LangGraph / CrewAI 等)* | **Olympus4SWE (`v0.5.0`)** |
| :--- | :--- | :--- | :--- |
| **核心定位** | 底层编码执行者 | 需业务方写代码组装的编排 SDK / 静态图轨道 | **驱动中立的多项目工程控制面 + 确定性物理护栏 + 本地资产层** |
| **多项目并发能力** | 单终端绑定单目录，多项目需手动切窗管理 | 需业务侧自建状态隔离、锁分片与崩溃恢复 | **单 Zeus 对话框非阻塞多项目真并发**：per-project 异步车道、`db_path` 分片 SQLite 写锁、12 并发池、统一多库冷对账与项目隔离 Dock |
| **执行范式** | 自由但缺乏跨任务工程护栏 | 易把强模型绑死在静态状态机轨道上 | **`Rail → Fence`**：默认 Markdown Skills + 物理原语（`update_plan` / `benchmark_guard` / `Test-Diff` / `os_bwrap`）；旧静态 YAML 流作为显式 opt-in |
| **底层执行驱动** | 绑定单一自家循环 | 需自行封装工具与执行循环 | **零内置 Coding Agent**：聚焦 **`pi` + `antigravity (ACP)` 一等公民双通道**（`6/6` 能力对齐、零静默降档），兼容 `codex`/`opencode`/`codebuddy`/`claude_code`/`zcode` |
| **防假绿灯与防死锁** | 自写自测，同上下文确认偏误 | 需自行构建评测与权限隔离 | 冻结 `GoalSpec` + **`Test-Diff` 审计**（允许合理改旧测、严禁偷松断言）+ `os_bwrap` 冷启动 Argus + **2 轮硬止损三选项裁决** |
| **可观测与注意力** | 终端刷屏，靠人工盯日志 | 偏黑盒脚本，缺少运行中动态视角 | **双区主布局**：左侧实时舞台（Orca 多体讨论剧场 ↔ 双态动态进度拓扑自动切换 + 项目切换器）+ L0 0 点击清单 + 多项目分组裁决 Dock |

---

## 2. 核心角色边界、并发隔离与双一等公民驱动

| 角色 / 模块 | `v0.5.0` 权责定位 | 不可逾越的边界 |
| :--- | :--- | :--- |
| **Zeus** *(全局大秘)* | 单对话框跨项目唯一主入口（原生持久 CLI + `LocalMcpBridge` + `ProjectHermesBridgeRunner`）：非阻塞并行向多项目派工、通过项目分组 Dock 开展零串台裁决、跨项目偏好召回。 | `_exec_lock` 仅锁元数据同步；对不可逆高危动作强制人类确认；不绕过 Hermes 直接微操底层编码子任务。 |
| **Hermes** *(单项目总管)* | 单项目独立异步车道技术 Orchestrator（原生持久 CLI + `HermesMcpBridge`）：四体需求对齐（`spec_deliberate` + 剧场事件富化）、通过 `update_plan` 维护动态路线、在隔离 `git worktree` 中通过 `spawn_worker(plan_step_id)` 原地充血派发工兵并组织独立验货。 | **绝不下场直接改业务源码**；不替人类拍板商业取舍；由确定性代码卡死写域、`Test-Diff` 与止损轮次。 |
| **Hephaestus** *(隔离编码工兵)* | 在独立 `git worktree` 中通过外部 `AgentDriver` 执行具体开发或修复任务（支持多项目 4+ 工兵并行）。 | 仅允许在 `write_scope` 内修改代码；禁止触碰冻结 `GoalSpec` 与仓外验证目录；改动受后置 `DiffGate` 与 `Test-Diff` 审计约束。 |
| **Argus** *(冷启动独立验货员)* | 零共享对话历史的冷启动进程，在 `os_bwrap` 隔离沙盒内独立拉起真服务、执行命令与 Playwright 浏览器实测（支持多项目并行验货）。 | 与编码工兵零共享上下文；结合 `extract_test_diff_audit` 严查静默弱化断言；连续 2 轮红牌自动触发 Zeus 止损裁决（`pass` 自动清零计数）。 |
| **Nyx** *(纯本地资产底座)* | 纯本地文件系统（`$OLYMPUS_HOME/context/`，`olympus memory`）：存放 `profile.md`、项目说明与 `lessons/` 教训，支持 FTS5/grep/vector 三路混合召回与离线 `Nyx Dream` 复盘；仓外验证底座保留 `specs/`、`receipts/`、`artifacts/` 与 `LaunchCard`。 | Markdown 是唯一真值，本地索引随时可丢弃重建；各项目 SQLite 库按 `db_path` 分片加锁零争抢。 |

### 纯外部驱动（`AgentDriver`）与双一等公民能力

按 [ADR-0002](adr/0002-meta-harness-driver-and-watchdog.md) 与架构不变量 #7，生产代码严禁内置或回退自研 Coding Agent：

- **一等公民双通道**：`pi` 与 `antigravity`（`agy` ACP）均完成 `6/6` `DriverCapabilities` 对齐（持久会话、标准 MCP、运行中 Steer、`git worktree` 隔离、结构化遥测与 `No Silent Thinking-Level Downgrade` 保护），支持可选配额回退链。
- **扩展生态驱动**：同时支持 `codex`、`opencode`、`codebuddy`、`claude_code`、`zcode`，并可通过 `register_external_driver` 接入第三方 Harness；无可用外部驱动时 fail-closed 抛出 `ExternalDriverUnavailableError`。
- **角色级异构混搭示例**：

```bash
uv run olympus run <run_id> \
  --worker-driver pi@gemini-helium \
  --reviewer-driver antigravity@gemini-helium
```

---

## 3. CLI 速查与可选配置

### 常用现代 CLI

```bash
# 启动双区工作台（默认监听 127.0.0.1:8765，RunSupervisor 默认 12 并发池）
uv run olympus serve

# 全局 Zeus 与单项目 Hermes
uv run olympus zeus ask "给当前仓库实现一个带幂等校验与完整测试的新接口"
uv run olympus hermes ask "检查当前项目上下文与活跃 worktree"

# 仓外验证底座与 bwrap 隔离状态检查
uv run olympus verify status --project my-app

# Nyx 本地 Markdown 资产与离线 Dream 复盘
uv run olympus memory status
uv run olympus memory search "历史教训"
uv run olympus memory dream

# 无头暂停/恢复会话（CI / 自动化脚本 / 评测）
uv run olympus session start "Add /healthz endpoint with tests" --workspace /path/to/repo
uv run olympus session reply <run_id> "批准规格，鉴权留到二期"
```

### 显式 Opt-In 静态工作流与分阶段 CLI

默认走 `Rail → Fence`（Markdown Skills + 物理护栏）；如需显式调用内置声明式 YAML 工作流（`src/olympus/graph/workflows/`）或分阶段直调，可通过以下命令查看与运行：

```bash
uv run olympus workflows
uv run olympus align "Add rate limiting to the search API" --critique
uv run olympus approve-spec <run_id>
uv run olympus plan <run_id> && uv run olympus approve-plan <run_id>
uv run olympus run <run_id> --apply
```

### 可选配置：并发池与自定义 LLM Gateway / 裸 API Key

- 可通过环境变量 `OLYMPUS_SUPERVISOR_MAX_WORKERS` 调整 `RunSupervisor` 并发池上限（`v0.5.0` 默认 `12`）。
- Olympus4SWE 默认直接复用本机已登录的外部 Agent CLI；仅在需要为可选网关或评测配置独立 Provider 与粘性故障转移池（`CredentialPool`）时，可配置环境变量或 `~/.olympus/providers.json`：

```bash
export OPENAI_API_KEY="sk-..."
# 可选：export OPENAI_BASE_URL="https://your-gateway.example/v1"
# 或：export ANTHROPIC_API_KEY="sk-ant-..."
```

---

## 4. `v0.5.0`（含 `v0.4.1` / `v0.4.2`）演进与两轮真机验收明细

完整实测数据与交互式可视化图表见 [docs/releases/v0.5.0/v04-to-v05-evolution.html](releases/v0.5.0/v04-to-v05-evolution.html) 与 [CHANGELOG.md](../CHANGELOG.md)：

- **静态与测试门禁**：`ruff` 0、`mypy` 0、`test_architecture_invariants.py` `16/16`、`os_bwrap` 隔离全绿、前端 `tsc --noEmit` 0 错误、前端单测 **`111/111`**、后端测试模块增至 **`117`** 个、GitHub CI **`11/11`** 全绿。
- **`v0.4.1 + v0.4.2` 真机联合验收（BlackNote F2，评论楼中楼 + 双栏详情，4/4 PASS）**：
  - 真实四体讨论在左侧实时执行舞台渲染队长 + 3 专员 FIFO 不抢话气泡与 9 条 Round 2 有向交叉挑刺 SVG 连线，中央待裁决卡完全无遮挡；
  - 真实 Hermes 零剧透自主调用 `update_plan` 4 次，`spawn_worker(plan_step_id)` 原地充血兑现节点；规格冻结交棒后左舞台自动从「讨论剧场」无缝切换至「执行进度」；
  - Argus 在 `os_bwrap` 沙盒 Round 1 真实捕获窄屏（`<=899px`）CSS Grid 重叠缺陷 → 自动修复 → Round 2 **PASS**，`npm test` **`85/85`**，浏览器主流程 Forensic = **`0`**。
- **`v0.5.0` 单 Zeus 对话框双项目真并发验收（BlackNote F3 收藏夹 + F5 编辑/草稿，5/5 PASS）**：
  - 单线程连续派发 Project A（`19.57s` 非阻塞返回）与 Project B（`12.05s` 非阻塞返回），双项目真实墙钟重叠 **`484.36s`（8m 04s）**，4 名 Hephaestus 工兵并行重叠 **`103.5s`**，双路 `os_bwrap` Argus 并发重叠 **`~129s`**；
  - 多项目并发裁决 Dock 分组胶囊（`All (2)` / 单项目 / 阶段徽标）单独拍板 Project A 后 Project B 状态与 `updated_at` 零变动；左舞台切换 F3/F5 完整保留中央输入框草稿；
  - F3 经 Argus R1 捕 HTTP 500 竞态 → 自动 R2 **`PASS`（`103/103`）**；F5 Argus R1 **`PASS`（`99/99`）**；全程 `database is locked` = **`0`**、跨项目串台 = **`0`**、浏览器 Forensic = **`0`**；
  - 双项目运行中 `pkill -9` 强杀重启冷对账：双库 `running_runs`、`running_workers` 与 `global.db` `running_delegations` 全部归零，`clarify = 0`，`failed_dbs = []`。

---

## 5. CI 机械守护的 7 条架构不变量

由 [tests/unit/test_architecture_invariants.py](../tests/unit/test_architecture_invariants.py) 与 [.github/workflows/ci.yml](../.github/workflows/ci.yml) 在每次 CI 中机械强检：

1. **确定性控制面 vs. 概率模型面**：状态迁移、写锁分片、多库冷对账、DAG/写域校验、`DiffGate`、`benchmark_guard`、`Test-Diff` 审计、2 轮止损与哈希审批归确定性 Python 代码独占。
2. **纯净底座（`core/`）**：`src/olympus/core/` 禁止导入任何同级 `olympus.*` 包、厂商 LLM SDK、Web/CLI 框架或 `tests`。
3. **厂商 SDK 隔离**：仅 `src/olympus/providers/` 允许导入 `openai` 或 `anthropic`。
4. **表现层解耦**：核心与运行时层禁止导入 `olympus.web`、`olympus.cli`、`fastapi`、`uvicorn` 或 `typer`。
5. **评测独立性**：严格单向依赖（`tests/evals/ → src/olympus/`），生产代码严禁导入 `tests`。
6. **前端契约纪律**：`web/src/` 禁止无类型 `.js`/`.jsx`；后端 OpenAPI 变动必须与 `web/src/api/schema.d.ts` 及 `src/olympus/web/static/` 零漂移同步。
7. **纯外部驱动执行（零自研 Coding Agent）**：生产代码严禁实现或回退内置 Coding Agent（`NativeDriver` / `AgentLoop`）；无可用外部驱动时 fail-closed 报错。

---

## 6. 仓库目录与本地开发验证

```text
Olympus4SWE/
├── src/olympus/
│   ├── core/          # Pydantic 严苛契约、SHA-256 指纹、DAG/写域校验、按 db_path 分片锁 SQLite WAL 状态与事件库
│   ├── harness/       # 外部 AgentDriver（pi/antigravity 等）、DiffGate、os_bwrap、benchmark_guard、Test-Diff 审计
│   ├── session/       # Zeus/Hermes 统一原生持久 CLI + MCP 控制面、per-project 异步车道、统一多库冷对账与 2 轮止损
│   ├── memory/        # Nyx 纯本地 Markdown 资产底座、三路混合召回与 Nyx Dream 离线复盘
│   ├── skills/        # Markdown Skills（pstack/hillclimb、pstack/verify 等软引导）
│   ├── stages/        # Stage 1 四角色多体讨论（spec_deliberate）、设计、编排执行与独立验货
│   ├── graph/         # 声明式 YAML 工作流引擎（显式 opt-in）
│   ├── providers/     # 厂商 SDK 薄隔离层与故障转移池（可选）
│   ├── web/           # FastAPI 服务、OpenAPI 0.5.0 契约、deliberation_theater / 双态拓扑投影、细粒度锁与预构建静态工作台
│   └── cli/           # Typer CLI（olympus / zeus / hermes / verify / memory / project / session）
├── web/               # React 19 + TypeScript + Tailwind v4 双区工作台（左侧实时舞台 + 多项目并发裁决 Dock + L2 动态执行图）
├── tests/
│   ├── unit/          # 117 个单测、契约、并发锁、架构不变量与 Playwright 浏览器 E2E 测试模块
│   └── evals/         # 独立评测套件、纯视觉黑盒 QA（vision_qa）与实测报告
└── docs/
    ├── ARCHITECTURE.md      # 架构设计主文档
    ├── GUIDE.md             # 本文档（v0.5.0 技术手册与工程详情）
    ├── assets/v0.5.0/       # GitHub 首页实机截图与 v0.5.0 并发数据流全景图
    ├── adr/                 # 架构决策记录（ADR-0001 .. ADR-0004）
    └── releases/            # v0.1.0 ~ v0.5.0 离线可视化架构与演进对比归档
```

```bash
# 后端检查与单测
uv run ruff check .
uv run mypy src
uv run pytest -q

# 前端契约同步、类型检查、单测与静态构建（仅修改 web/ 或 API 契约时需要）
pnpm --dir web generate:api
pnpm --dir web typecheck
pnpm --dir web test
pnpm --dir web build
```

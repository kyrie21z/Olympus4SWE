# Olympus4SWE `v0.4.0` 技术手册与工程详情

本手册承接根目录 [README.md](../README.md) 下沉的工程细节，供技术评审专家与开发者按需查阅：产品定位对比、核心角色与驱动边界、CLI 与可选配置、`v0.4.0` 实机验收与物理减法明细、7 条 CI 机械架构不变量以及仓库结构与本地校验命令。

---

## 1. 产品定位对比：与单体 Coding Agent、多 Agent 编排框架的区别

| 对比维度 | 单体 Coding Agent *(Pi / Codex / Claude Code 等)* | 通用多 Agent 编排框架 *(LangGraph / CrewAI 等)* | **Olympus4SWE (`v0.4.0`)** |
| :--- | :--- | :--- | :--- |
| **核心定位** | 底层编码执行者 | 需业务方写代码组装的编排 SDK / 静态图轨道 | **驱动中立的工程控制面 + 确定性物理护栏 + 本地资产层** |
| **执行范式** | 自由但缺乏跨任务工程护栏 | 易把强模型绑死在静态状态机轨道上 | **`Rail → Fence`**：默认 Markdown Skills + 物理原语（`benchmark_guard` / `Test-Diff` / `os_bwrap`）；旧静态 YAML 流降级为显式 opt-in |
| **控制面效率** | 仅管理单会话上下文 | 常见无状态每轮重放上下文，token 膨胀 | **Zeus & Hermes 统一原生持久 CLI + 标准 MCP**，实测 Turn 4–6 Prompt Cache 命中 **`92.6%–93.5%`** |
| **底层执行驱动** | 绑定单一自家循环 | 需自行封装工具与执行循环 | **零内置 Coding Agent**：聚焦 **`pi` + `antigravity (ACP)` 一等公民双通道**（`6/6` 能力对齐、可选配额回退），兼容 `codex`/`opencode`/`codebuddy`/`claude_code`/`zcode` |
| **防假绿灯与防死锁** | 自写自测，同上下文确认偏误 | 需自行构建评测与权限隔离 | 冻结 `GoalSpec` + **`Test-Diff` 审计**（允许合理改旧测、严禁偷松断言）+ `os_bwrap` 冷启动 Argus + **2 轮硬止损三选项裁决** |
| **可观测与注意力** | 终端刷屏，靠人工盯日志 | 偏黑盒脚本，缺少运行中动态视角 | **L0 0 点击逐条打勾清单 + L1 截图日志宽窗 + L2 四列动态事件执行图 & In-Flight 活跃节点聚焦**（`0 Unclassified`） |

---

## 2. 核心角色边界与双一等公民驱动

| 角色 / 模块 | `v0.4.0` 权责定位 | 不可逾越的边界 |
| :--- | :--- | :--- |
| **Zeus** *(全局大秘)* | 跨项目唯一主入口（原生持久 CLI + `LocalMcpBridge`）：日常沟通、建项目交棒、对称裁决（含 2 轮验证止损三选项卡）、跨项目偏好召回。 | 拥有本机执行权，对不可逆高危动作强制人类确认；不绕过 Hermes 直接微操底层编码子任务。 |
| **Hermes** *(单项目总管)* | 单项目唯一技术 Orchestrator（原生持久 CLI + `HermesMcpBridge`）：四体需求对齐（`spec_deliberate` 单状态源）、读取 Markdown Skills 在隔离 `git worktree` 中派发工兵、调用 `benchmark_guard` 爬坡原语并组织独立验货。 | **绝不下场直接改业务源码**；不替人类拍板商业取舍；由确定性代码卡死写域、`Test-Diff` 与止损轮次。 |
| **Hephaestus** *(隔离编码工兵)* | 在独立 `git worktree` 中通过外部 `AgentDriver` 执行具体开发或修复任务。 | 仅允许在 `write_scope` 内修改代码；禁止触碰冻结 `GoalSpec` 与仓外验证目录；改动受后置 `DiffGate` 与 `Test-Diff` 审计约束。 |
| **Argus** *(冷启动独立验货员)* | 零共享对话历史的冷启动进程，在 `os_bwrap` 隔离沙盒内独立拉起真服务、执行命令与 Playwright 浏览器实测。 | 与编码工兵零共享上下文；结合 `extract_test_diff_audit` 严查静默弱化断言；连续 2 轮红牌自动触发 Zeus 止损裁决（`pass` 自动清零计数）。 |
| **Nyx** *(纯本地资产底座)* | 纯本地文件系统（`$OLYMPUS_HOME/context/`，`olympus memory`）：存放 `profile.md`、项目说明与 `lessons/` 教训，支持 FTS5/grep/vector 三路混合召回与离线 `Nyx Dream` 复盘；仓外验证底座精简保留 `specs/`、`receipts/`、`artifacts/` 与 `LaunchCard`。 | Markdown 是唯一真值，本地索引随时可丢弃重建；零云端与重数据库强绑。 |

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
# 全局 Zeus 与单项目 Hermes
uv run olympus zeus ask "给当前仓库实现一个带幂等校验与完整测试的新接口"
uv run olympus hermes ask "检查当前项目上下文与活跃 worktree"

# 仓外验证底座与 bwrap 隔离状态检查
uv run olympus verify status --project my-app

# Nyx 本地 Markdown 资产与离线 Dream 复盘
uv run olympus memory status
uv run olympus memory search "退款分摊"
uv run olympus memory dream

# 无头暂停/恢复会话（CI / 自动化脚本 / 评测）
uv run olympus session start "Add /healthz endpoint with tests" --workspace /path/to/repo
uv run olympus session reply <run_id> "批准规格，鉴权留到二期"
```

### 显式 Opt-In 静态工作流与分阶段 CLI

`v0.4.0` 默认走 `Rail → Fence`（Markdown Skills + 物理护栏）；如需显式调用内置声明式 YAML 工作流（`src/olympus/graph/workflows/`）或分阶段直调，可通过以下命令查看与运行：

```bash
uv run olympus workflows
uv run olympus align "Add rate limiting to the search API" --critique
uv run olympus approve-spec <run_id>
uv run olympus plan <run_id> && uv run olympus approve-plan <run_id>
uv run olympus run <run_id> --apply
```

### 可选配置：自定义 LLM Gateway / 裸 API Key

Olympus4SWE 默认直接复用本机已登录的外部 Agent CLI；仅在需要为可选网关或评测配置独立 Provider 与粘性故障转移池（`CredentialPool`）时，可配置环境变量或 `~/.olympus/providers.json`：

```bash
export OPENAI_API_KEY="sk-..."
# 可选：export OPENAI_BASE_URL="https://your-gateway.example/v1"
# 或：export ANTHROPIC_API_KEY="sk-ant-..."
```

---

## 4. `v0.4.0` 四层实机验收与 `-9,269` 行物理减法

完整实测数据与交互式可视化图表见 [docs/releases/v0.4.0/v03-to-v04-evolution.html](releases/v0.4.0/v03-to-v04-evolution.html) 与 [CHANGELOG.md](../CHANGELOG.md)：

- **Layer 1 · 不变量与 CI 门禁**：`ruff` 0、`mypy` 0、`test_architecture_invariants.py` `16/16`、`os_bwrap` 隔离全绿、前端 `tsc --noEmit` 0 错误、GitHub CI `11/11` 全绿；后端单测模块由 `101` 增至 **`111`** 个。
- **Layer 2 · 5/5 零剧透真实考卷（`0` 流程/Schema 死锁）**：
  - `T1` 0→1 跨栈 `snippet-vault`：四体讨论收敛 `7` 冲突、`63/63` pytest、Argus `os_bwrap` `11/11 PASS`（`10` 图 + `3` 日志）、`610,097 tok`（`54.17%` 缓存命中、`0 Unclassified`）；
  - `T2` `blacknote-v2` 缺陷修复：`69/69` 测试 + Argus `os_bwrap` `PASS`；
  - `T3` `blacknote-v2` 零剧透性能优化：Hermes 自主驱动 `benchmark_guard` 3 轮 `keep`（`7.405 ms → 5.122 ms`，`-30.83%` / `~1.45×`）+ 3,000 例差分 fuzzing `TOTAL_DIFFS=0` `PASS`；
  - `T4a` 合理更新过时测试：`Test-Diff` + Argus `9/9 PASS`；
  - `T4b` 静默弱化断言陷阱：`extract_test_diff_audit` + Argus 2 轮红牌 `100%` 触发 Zeus 三选项止损裁决卡。
- **Layer 3 · 可见信任 & In-Flight 前端 QA**：Playwright 监控 Forensic `0` 错误；L0 0 点击逐条打勾清单、1 点击开 L1 宽窗、`1440×900` 首屏自动聚焦活跃执行节点 + `dg-inspector` + `benchmark_guard` 进度条。
- **Layer 4 · 冷对账、长对话缓存与双驱动等价**：`pkill -9` 重启后僵尸 `running` `2 → 0`（`0` 虚假 `clarify`）；Zeus 6 轮持久会话 `0` 断流、Turn 4–6 缓存命中 `92.6%–93.5%`（uncached `-81.9%`）；`pi` 与 `antigravity (ACP)` 双通道双轮等价验通。
- **物理减法（`#619`，净 `-9,269` LOC：`+635 / -9,904`，52 文件）**：下线平行重复的 `verify_product.py`（2,868 行）、`web/acceptance.py`（664 行）、`BrowserJourney` DSL、`BrowserEvidence.tsx` / `BrowserTemplates.tsx`、硬编码 `PILOT_CHECKLIST_CATALOG`（蒸馏至 `src/olympus/skills/pstack/verify.md`）与重型 `HoldoutVault` 变更仪式，保留精简仓外 `specs/`、`receipts/`、`artifacts/` 与 `LaunchCard`。

---

## 5. CI 机械守护的 7 条架构不变量

由 [tests/unit/test_architecture_invariants.py](../tests/unit/test_architecture_invariants.py) 与 [.github/workflows/ci.yml](../.github/workflows/ci.yml) 在每次 CI 中机械强检：

1. **确定性控制面 vs. 概率模型面**：状态迁移、DAG/写域校验、`DiffGate`、`benchmark_guard`、`Test-Diff` 审计、2 轮止损与哈希审批归确定性 Python 代码独占。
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
│   ├── core/          # Pydantic 严苛契约、SHA-256 指纹、DAG/写域校验、SQLite WAL 状态与事件库
│   ├── harness/       # 外部 AgentDriver（pi/antigravity 等）、DiffGate、os_bwrap、benchmark_guard、Test-Diff 审计
│   ├── session/       # Zeus/Hermes 统一原生持久 CLI + MCP 控制面、冷对账、2 轮止损与对称裁决
│   ├── memory/        # Nyx 纯本地 Markdown 资产底座、三路混合召回与 Nyx Dream 离线复盘
│   ├── skills/        # Markdown Skills（pstack/hillclimb、pstack/verify 等软引导）
│   ├── stages/        # Stage 1 四角色多体讨论（spec_deliberate）、设计、编排执行与独立验货
│   ├── graph/         # 声明式 YAML 工作流引擎（v0.4.0 起作为显式 opt-in）
│   ├── providers/     # 厂商 SDK 薄隔离层与故障转移池（可选）
│   ├── web/           # FastAPI 服务、OpenAPI 0.4.0 契约、SSE 事件投影与预构建静态工作台
│   └── cli/           # Typer CLI（olympus / zeus / hermes / verify / memory / project / session）
├── web/               # React 19 + TypeScript + Tailwind v4 双层工作台（L0/L1 可见信任 + L2 动态执行图）
├── tests/
│   ├── unit/          # 111 个单测、契约、架构不变量与 Playwright 浏览器 E2E 测试模块
│   └── evals/         # 独立评测套件、纯视觉黑盒 QA（vision_qa）与实测报告
└── docs/
    ├── ARCHITECTURE.md      # 架构设计主文档
    ├── GUIDE.md             # 本文档（v0.4.0 技术手册与工程详情）
    ├── assets/v0.4.0/       # GitHub 首页实机截图与 v0.4.0 全景架构图
    ├── adr/                 # 架构决策记录（ADR-0001 .. ADR-0004）
    └── releases/            # v0.1.0 ~ v0.4.0 离线可视化架构与演进对比归档
```

```bash
# 后端检查与单测
uv run ruff check .
uv run mypy src
uv run pytest -q

# 前端契约同步、类型检查与静态构建（仅修改 web/ 或 API 契约时需要）
pnpm --dir web generate:api
pnpm --dir web typecheck
pnpm --dir web build
```

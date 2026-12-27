# Olympus4SWE 技术手册与工程详情

本手册承接根目录 [README.md](../README.md) 中精简下沉的工程细节，供评审专家与开发者按需查阅：产品定位对比、核心角色边界、完整 CLI 与驱动配置、详细实测对照数据、7 条 CI 机械架构不变量以及仓库目录与本地验证命令。

---

## 1. 产品定位对比：与单体 Coding Agent、多 Agent 编排框架的区别

| 对比维度 | 单体 Coding Agent *(Claude Code / Codex / Pi 等)* | 通用多 Agent 编排框架 *(LangGraph / CrewAI 等)* | **Olympus4SWE** |
| :--- | :--- | :--- | :--- |
| **核心定位** | 底层编码执行者 | 需业务方写代码组装的编排 SDK / 固定图轨道 | **驱动中立的工程控制面 + 独立验货 + 本地资产层** |
| **执行自由度** | 自由但缺乏跨任务工程护栏 | 容易陷入“强模型被固定状态机绑手脚” | **Flexible Execution**：主力按 Skill + Worktree 自由派活；9 条工作流降格为小模型省钱外骨骼 |
| **底层 Coding Agent** | 绑定自家单一循环 | 需自行封装工具与执行循环 | **纯外部驱动（零自研 Coding Agent）**，直接托管你已有的 `pi`/`codex`/`opencode`/`codebuddy`/`claude_code`/`antigravity`/`zcode` |
| **注意力管理** | 全程盯终端输出、手动拆活救火 | 偏黑盒脚本，缺少决策级交互界面 | **L0 / L1 / L2 渐进白盒**：90% 安静托管、关键路口对称选择题、10% 按需深潜 Ariadne |
| **防“假绿灯”机制** | 自写自测，同上下文确认偏误 | 需自行设计测试与权限隔离 | **物理权限隔离四闭环**：冻结验货单 + 仓外 Holdout Vault + 零历史冷启动真跑 + 2 轮硬止损 |
| **项目记忆与资产** | 随会话结束或切换工具归零 | 强绑外部向量库或云端记忆服务 | **Nyx 纯本地 Markdown 真值**（`$OLYMPUS_HOME`），可丢弃索引 + 离线 `Nyx Dream` 沉淀 |

---

## 2. 核心角色边界与纯外部驱动机制

| 角色 / 模块 | 权责定位 | 不可逾越的边界 |
| :--- | :--- | :--- |
| **Zeus** *(全局大秘)* | 跨项目唯一主入口（`olympus zeus`）：日常对话、建项目自动交棒、对称强上报裁决、跨项目偏好召回。 | 拥有本机执行权，但对删库/强推等不可逆高危操作强制人类确认；不绕过 Hermes 直接微操底层编码子任务。 |
| **Hermes** *(单项目总管)* | 单项目唯一技术 Orchestrator（`olympus hermes`）：开工摸底定验货单、读项目 Markdown Skill 在隔离 `git worktree` 中派生外部 Coding Agent 自由编排；按需调用 9 条确定性工作流给便宜小模型托底省钱。 | **绝不下场直接改业务源码**；不替人类拍板商业取舍；由确定性代码卡死预算、写域与停滞保护。 |
| **独立验证体系** *(Prometheus / Argus / Momus)* | 冻结 `GoalSpec`、0-token 逃生舱预检、后置 `DiffGate`、仓外 `Holdout Vault` 与冷启动真跑复核。 | 写代码 Agent 与验货员零共享对话历史、物理隔离考卷权限、重型返工硬卡 2 轮止损。 |
| **Nyx** *(本地资产底座)* | 纯本地文件系统（`$OLYMPUS_HOME/context/`，`olympus memory`）：存放 `profile.md`、项目说明书与启动卡、`lessons/` 踩坑教训与仓外保底集；内置三路混合召回（FTS5 + grep + vector）与离线 `Nyx Dream` 复盘。 | Markdown 是唯一真值，本地检索索引随时可丢弃重建；零云端与重数据库强绑。 |

### 纯外部驱动（`AgentDriver`）与异构角色混搭

按 [ADR-0002](adr/0002-meta-harness-driver-and-watchdog.md) 与架构不变量 #7，生产代码严禁内置或回退自研 Coding Agent：

- **内置支持的外部驱动**：`pi`、`codex`、`opencode`、`codebuddy`、`claude_code`、`antigravity`（`agy`）、`zcode`，支持通过 `register_external_driver` 扩展第三方 Harness。
- **Fail-Closed 策略**：`auto` 自动探测本机已安装驱动；若本机无可用外部驱动，直接抛出 `ExternalDriverUnavailableError`。
- **角色级异构混搭示例**（编码与独立盲审可跨驱动/跨模型分离）：

```bash
uv run olympus run <run_id> \
  --worker-driver pi@gpt-4o \
  --reviewer-driver claude_code@claude-sonnet
```

---

## 3. CLI 速查与可选高级配置

### 常用现代 CLI

```bash
# 全局 Zeus 与单项目 Hermes
uv run olympus zeus ask "给当前仓库接入满 100 减 20 优惠券核销并防并发重用"
uv run olympus hermes ask "检查当前项目启动卡与活跃 worktree"

# 仓外独立验货与 Holdout 保底考卷管理
uv run olympus verify init --project my-app
uv run olympus verify status --project my-app
uv run olympus verify approve-holdout --project my-app <proposal_id>

# Nyx 本地 Markdown 资产与离线 Dream 复盘
uv run olympus memory status
uv run olympus memory search "退款分摊"
uv run olympus memory dream

# 无头暂停/恢复会话（CI / 自动化脚本 / 评测）
uv run olympus session start "Add /healthz endpoint with tests" --workspace /path/to/repo
uv run olympus session reply <run_id> "批准规格，鉴权留到二期"
```

### 可选高级配置：自定义 LLM Gateway / 裸 API Key

Olympus4SWE 主打直接复用本机已有外部 Agent CLI；若需为控制面轻量路由或自定义 OpenAI-Compatible / Anthropic 网关配置独立 Provider 与多 Key 粘性故障转移池（`CredentialPool`），可设置环境变量或 `~/.olympus/providers.json`：

```bash
export OPENAI_API_KEY="sk-..."
# 可选：export OPENAI_BASE_URL="https://your-gateway.example/v1"
# 或：export ANTHROPIC_API_KEY="sk-ant-..."
```

```json
{
  "providers": {
    "my-gateway": {
      "dialect": "openai-chat",
      "default_model": "my-model",
      "base_url": "https://gateway.example/v1",
      "api_key_env": "MY_GATEWAY_API_KEY",
      "default": true
    }
  }
}
```

### 进阶分阶段 CLI 与内置降本工作流

通过 `uv run olympus workflows` 可查看全部声明式 YAML 工作流定义（位于 `src/olympus/graph/workflows/`），供小模型防跑偏或高频稳产场景按需调用：

```bash
uv run olympus align "Add rate limiting to the search API" --critique
uv run olympus clarify <run_id> --answer AMB-1="Per-IP sliding window"
uv run olympus approve-spec <run_id>
uv run olympus design <run_id> && uv run olympus approve-design <run_id>
uv run olympus plan <run_id> && uv run olympus approve-plan <run_id>
uv run olympus run <run_id> --apply
```

---

## 4. 工程验证与实测对照

### 4.1 实机对照：单兵 `Pure Pi 1.5.2` vs. `Olympus4SWE`（`BlackNote Dev`）

在“面向 AI 工程师的图文社区应用 BlackNote”任务上，两者均基于同一小模型 `qwen3.8-flash` 运行（完整实拍截图与账本明细见 [docs/releases/v0.1.0/blacknote-pure-pi-vs-o4e.html](releases/v0.1.0/blacknote-pure-pi-vs-o4e.html)）：

| 实测维度 | Pure Pi 1.5.2 *(单兵快速原型)* | Olympus4SWE *(v0.1.0 · `run-4e19c8d93539`)* | 客观工程解读 |
| :--- | :--- | :--- | :--- |
| **承接范围与代码规模** | 4 条边界条件 · 8 文件 / `1,450 LOC`（Node 单体原型） | 5 项完整用户能力（含预置 SVG 图文与关注流）· 33 文件 / `6,804 LOC`（FastAPI + SQLite） | 轻量原型选单兵更快；多能力并发演进项目由 4 波次 7 切片并行 DAG 守住分层边界。 |
| **自动化验证与拦截** | 21 项 API 集成测试，缺前端真实浏览器校验 | **0-token 逃生舱拦截 1 次裸 `# noqa` 并自愈**；**`27/27` 交付验收全绿 + `9/9` Playwright 重启 E2E 全绿**（`console error = 0`） | 独立验货与洁净目录实机重启测试直接暴露并消灭了“能跑但重启丢数据/前端报错”的隐蔽缺陷。 |
| **耗时与估算成本** | `5m 20s` · `1.00M` tokens · 约 `¥0.23` | 活跃约 `102m` · `27.03M` tokens · 约 `¥4.65`（较前一版本 `47.99M` 下降 `43.7%`） | **诚实代价**：多波次隔离与独立复核会显著增加耗时与 Token；因此我们推行按风险分级开关与 `Rail → Fence`（小模型才套固定工作流，强模型自由编排）。 |

### 4.2 仓内可复现评测基线

| 验证项目 | 实测结果（注明条件与样本量） | 原始报告 / 源码 |
| :--- | :--- | :--- |
| **Zeus Routing v2 无剧透路由评测** | 54 例实时评测（`qwen3.8-flash`）：Strict Top-1 **`93.6%`**、10-Class Macro F1 **`92.1%`**、Deliberative Overkill **`0.0%`**、Scope Grounding **`93.8%`** | [summary.md](../tests/evals/reports/zeus_routing_v2_live_v1/summary.md) |
| **多视角审议 vs. 常规蓝图对照** | 3 例架构争议基准（`qwen3.8-flash`）：Tradeoff 权衡轴覆盖 **`100.0%` vs `56.7%`**（`+43.3%`）、Schema 首过率 **`84.4%` vs `55.6%`**（`+28.9%`）、只读仓完好率 **`100%`**（Token `3.11x`） | [summary.md](../tests/evals/reports/deliberative_blueprint_baseline_v1/summary.md) |
| **持续回归与机械架构守护** | **`94` 个**单测 / 契约 / 架构不变量 / Playwright 浏览器测试文件，CI 机械强制 7 条架构红线 | [tests/unit/](../tests/unit/) · [test_architecture_invariants.py](../tests/unit/test_architecture_invariants.py) |

---

## 5. CI 机械守护的 7 条架构不变量

由 [tests/unit/test_architecture_invariants.py](../tests/unit/test_architecture_invariants.py) 与 [.github/workflows/ci.yml](../.github/workflows/ci.yml) 在 CI 中机械强检：

1. **确定性控制面 vs. 概率模型面**：状态迁移、DAG/写域校验、`DiffGate`、单调预算账本与哈希绑定审批归确定性 Python 代码独占。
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
│   ├── harness/       # 外部 AgentDriver（pi/codex/opencode/codebuddy/claude_code/antigravity/zcode）、DiffGate、HoldoutVault、worktree 沙盒
│   ├── session/       # Zeus 全局控制面、Hermes 单项目总管、无头会话运行器与对称强上报协议
│   ├── memory/        # Nyx 纯本地 Markdown 资产底座、三路混合召回与 Nyx Dream 离线复盘
│   ├── stages/        # Stage 1 四体需求对齐、Stage 2a 设计、编排执行、Post-DAG Argus 与实机 E2E 验货
│   ├── graph/         # 声明式 YAML 工作流引擎与 9 条可选降本工作流插件
│   ├── providers/     # 厂商 SDK 薄隔离层与多 Key 故障转移池（可选）
│   ├── web/           # FastAPI 服务、OpenAPI 契约、SSE 事件投影与预构建静态工作台
│   └── cli/           # Typer CLI（olympus / zeus / hermes / verify / memory / project / session）
├── web/               # React 19 + TypeScript + Tailwind v4 双层工作台（L0/L1 Zeus + L2 Ariadne）
├── tests/
│   ├── unit/          # 94 个单测、契约、架构不变量与 Playwright 浏览器 E2E 测试文件
│   └── evals/         # 独立评测套件、数据集与实测报告
├── benchmarks/        # BlackNote Dev 纵向全生命周期基准记录
└── docs/
    ├── ARCHITECTURE.md      # 产品架构与演进设计主文档
    ├── GUIDE.md             # 本文档（技术手册、对比表、CLI 与 CI 细则）
    ├── architecture-v2.html # 自包含本地交互式架构图（浏览器直接打开）
    ├── assets/v0.3.0/       # GitHub 首页实机截图与架构全景图
    ├── adr/                 # 架构决策记录（ADR-0001 .. ADR-0004）
    └── releases/            # 各版本离线可视化与实测对照归档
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

# Olympus4SWE

[English](README.md) | 简体中文

**以第一性原理驱动的 Agent-Native 全生命周期软件工程系统。**

Olympus4SWE 将**确定性 SDLC 控制面**（Python 3.13 + SQLite WAL + FastAPI）、**纯外部驱动执行层**（`pi` / `opencode` / `codebuddy` / `codex` 及第三方注册 `AgentDriver`，零自研内置 Coding Agent）、本地优先的 **Nyx** 上下文资产底座（`$OLYMPUS_HOME`）以及极简双层 **Zeus-first L1 + Ariadne L2** Web 工作台有机结合，提供省心托管且可独立验货的工程交付闭环。

> **产品架构 v2（目标版本里程碑：`v0.2.0`）：** 面对“强模型正在吞掉固定工作流”的趋势，Olympus4SWE 将重心聚焦于模型无法替代的三根支柱——**（1）省心托管与注意力保护（Zeus + Hermes）**、**（2）权限物理隔离的独立验证体系**、**（3）越用越懂项目的本地资产（Nyx）**；原有 9 条确定性工作流降级为后台工具箱中面向小模型的省钱外骨骼。详见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) 与自包含交互式全景架构图 [docs/architecture-v2.html](docs/architecture-v2.html)。
>
> **核心不变量：** LLM 负责提出规格、架构设计、任务规划、编写代码/测试与独立审查；确定性代码独占状态迁移、SHA-256 哈希绑定的人类审批、不相交 `write_scope` 的 DAG 校验、后置 `Diff Gate` 越界拦截、单调预算账本与有界返工收敛。

---

## 为什么做 Olympus4SWE

Olympus4SWE 不依赖重型黑盒编排框架，而是从第一性原理出发，直面 Agent 软件工程中 4 个不可简化的根本痛点：

1. **意图模糊 → 从一开始就做偏**：Stage 1（`Align`）先对仓库做只读取证，识别真正阻塞实现的歧义（可选冷启动并行多视角挑刺），通过异步重合成保留人类澄清补充，在写第一行代码前先冻结经人类批准、含明确 `out_of_scope` 边界的 EARS 范式 `GoalSpec`。
2. **长程上下文衰减 & 并发修改互相踩踏**：Stage 2a（`Design`）先锁死白盒模块边界与跨模块接缝（`DesignSpec`），再由规划器生成经校验的 Task DAG（在 `tdd_first` 与 `vertical_slices` 拓扑下采用并行垂直切片），为并发节点分配严格不相交的 `write_scope`，在独立 `git worktree` 沙盒中执行并通过后置 `Diff Gate` 强校验。
3. **自写自审的确认偏误**：编排器先执行 0-token 逃生舱预门禁与洁净目录实机 E2E 检查（`verify_product`），冷启动的 `Momus`（代码审查）与 `Argus`（独立验收，在符合条件的远程 Provider 且已安装 `pi` 时默认走 `pi`）则在**零共享历史上下文**的前提下，对照冻结契约审查代码 Diff 与检查输出，触发 `Hephaestus` 按需修复；缺陷按 `Important` / `Nit` 分级并受限于有界返工上限（单任务默认 `max_cycles=3`；多任务 Post-DAG 统一复核修复默认 `max_repair_rounds=2`）。
4. **过程黑盒、难以观测与中途纠偏**：每一次状态迁移、工具里程碑、Diff、交付检查与人工裁决都写入只追加 SQLite 事件表，并通过 SSE 实时投影到工作台；操作者可在运行中发送 `steer` 纠偏或安全暂停，不悄悄丢弃已有工作。

---

## 四层全景架构与核心角色

> 完整 v2 产品蓝图与面向 `v0.2.0` 的分期路线：**[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)** · 交互式全景架构图：**[docs/architecture-v2.html](docs/architecture-v2.html)**

```mermaid
flowchart TB
    L0["L0 · 极简双层 Web 工作台\nL1 Zeus 主交互屏（90%）｜ L2 Ariadne 详情深潜（10%）"]
    L1["L1 · Zeus（全局大秘）\n唯一用户主入口 · 跨项目统筹 · 无偏见对称裁决 · 零读仓"]
    L2["L2 · Hermes（单项目技术总管 / Orchestrator）\n主力：读 Markdown Skill 自由编排（Worktree + 外部驱动）\n插件：9 条确定性工作流（小模型省钱外骨骼）"]
    L3["L3 · 独立验证体系（物理隔离：写代码 / 改考卷 / 验货）\n验货单 · 仓外隐藏保底集 · 冷启动真跑验货员 · 验货证据包（2 轮硬止损）"]
    L4["L4 · Nyx 本地上下文与资产底座（$OLYMPUS_HOME）\n个人档案 · 项目启动卡与教训 · 仓外隐藏保底集 · Nyx Dream 复盘"]

    L0 --> L1 --> L2 --> L3
    L3 -. "2 轮止损 / 红线上报" .-> L1
    L3 <--> L4
```

| 角色 / 层级 | 职责定位 |
| :--- | :--- |
| **Zeus** *(L1 · 全局大秘与审批权威)* | 唯一顶层跨项目主入口（`olympus zeus`），承接日常对话、新建项目自动交棒、无偏见对称强上报裁决与跨项目偏好管理——严格**零读仓**。 |
| **Hermes** *(L2 · 单项目技术总管)* | 单项目唯一技术 Orchestrator（`olympus hermes`），从单层路由演进为总管：开工定验货单、读项目 Markdown Skill 在隔离 `git worktree` 中派生外部 `AgentDriver` 自由编排（或按需调用 9 条确定性工作流给小模型托底省钱），绝不亲自下场改源码。 |
| **独立验证体系** *(L3 · Prometheus / Momus / Argus)* | 物理隔离“写代码、改考卷、验货”权限：`Prometheus` 冻结 `GoalSpec`/验货单，`Diff Gate` 拦截越界改动，冷启动 `Momus`/`Argus` 与真跑验货员零历史独立实测并出具红黄牌证据包（硬卡 2 轮止损）。 |
| **Athena & Hephaestus** *(设计 / 编码执行角色)* | 在确定性工作流或 Hermes 派工中，`Athena` 负责白盒 `DesignSpec` + `TaskPlan` DAG 拆包，`Hephaestus` 通过外部 `AgentDriver`（`pi` / `opencode` / `codebuddy` / `codex`）在隔离沙盒内实现任务。 |
| **Nyx** *(L4 · 本地上下文与资产底座)* | 纯本地 Markdown 真值 + 可丢弃三路混合检索（`$OLYMPUS_HOME`，`olympus memory`），沉淀个人档案、项目启动卡与教训、仓外隐藏老功能保底集及离线 **Nyx Dream** 复盘。 |

**极简双层 Web 工作台**基于同一份 SQLite 事件流提供两层协同视图：
- **L1 · Zeus-first 主交互屏（90% 时间）**：类似聊天工具的极简界面，左侧管理项目与会话，中间是 Zeus 连续对话流，右侧可抽拉 Nyx 便签，仅浮出 3 类高价值卡片（**澄清选项框**、**强上报裁决卡**、**验货证据单**）。
- **L2 · Ariadne 详情深潜页（10% 按需钻取）**：无损保留原版所有重型观测视图——双图联动实时拓扑（Workflow Graph + Task DAG，基于 React Flow + ELK）、哈希绑定契约审阅、Product E2E 实机截图、任务矩阵、事件瀑布流与完整日志。

---

## 快速开始

### 环境要求

- **Python 3.13+**、[`uv`](https://docs.astral.sh/uv/) 与 **Git**
- **Node.js 22+ & `pnpm`** *（可选——仅在开发 `web/` 前端时需要；运行时 `olympus serve` 直接提供仓库内预构建静态资源，零 Node 依赖）*
- **外部 Coding Agent CLI** *（真实编码执行所需——如 `pi`、`opencode`、`codebuddy` 或 `codex`；Olympus4SWE 严守纯外部驱动不变量，零自研内置 Coding Agent）*

### 1. 安装依赖

```bash
git clone https://github.com/kyrie21z/Olympus4SWE.git
cd Olympus4SWE
uv sync --locked
```

### 2. 配置 LLM Provider

Olympus4SWE 将厂商 SDK 隔离在数据驱动的 `ProviderRegistry` 与粘性故障转移 `CredentialPool` 之后。配置内置 `openai` 或 `anthropic` 环境变量即可直接运行：

```bash
# OpenAI 或任意 OpenAI-Compatible 网关
export OPENAI_API_KEY="sk-..."
# 可选覆盖项：
# export OPENAI_BASE_URL="https://your-gateway.example/v1"
# export OLYMPUS_MODEL="gpt-4o-mini"

# 或使用 Anthropic
export ANTHROPIC_API_KEY="sk-ant-..."
# export ANTHROPIC_BASE_URL="https://api.anthropic.com"
```

如需接入自定义 OpenAI-Compatible / Anthropic 网关、多 Key 池（`api_keys_env`）、自定义请求头或默认模型，可在 `~/.olympus/providers.json`、`<repo>/.olympus/providers.json` 或 `OLYMPUS_PROVIDERS_FILE` 指定的路径添加配置：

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

### 3. 启动 Web 工作台

```bash
uv run olympus serve
```

在浏览器打开 **`http://127.0.0.1:8765`** 即可使用 **Oracle Board** 与 **Ariadne**（可通过 `--host`、`--port`、`--workspace /path/to/repo`、`--db` 自定义启动参数）。

---

## 工作流、CLI 与无头会话

### 内置声明式工作流 *（可选确定性降本插件）*

所有工作流以纯数据 YAML 定义在 `src/olympus/graph/workflows/` 下，可通过 `uv run olympus workflows` 查看。在 **Architecture v2** 下，9 条结构化工作流（另含 `direct_agent`）定位为 Hermes 工具箱中的可选确定性插件——特别适合配便宜小模型托底防跑偏或高频稳产任务，不再强制强模型走固定脚本。代表条目如下：

| 工作流 | 拓扑策略 | 人工闸门 | 适用场景 |
| :--- | :--- | :--- | :--- |
| `full_sdlc_tdd` | `tdd_first` | 全闸门开启 | 完整 SDLC（`intake → align → critic → design → plan → execute`），采用 TDD 优先的垂直切片（tracer-bullet）推进。 |
| `product_blueprint` | `modular_product` | 全闸门开启 | 产出冻结的 `GoalSpec`、白盒 `DesignSpec` 与 Wave 0/1/2 `TaskPlan`，并在计划获批后停止（`stop_after: plan`）。 |
| `repo_fast_patch` | `minimal_patch` | 自动放行 | 面向仓库小型修复、CI 与脚本化调用的轻量单波次补丁闭环。 |

### 无头暂停/恢复会话 CLI（`olympus session`）

面向脚本、CI 与外部评测框架，`olympus session` 每次调用输出稳定、可机读的 `SessionEnvelope` JSON（`status`: `needs_input | completed | failed`；`pause_kind`: `clarify | approval | blocked | plan_handoff`）：

```bash
# 针对目标仓库发起一次工作流会话
uv run olympus session start "Add a /healthz JSON endpoint with tests" \
  --workspace /path/to/repo \
  --workflow full_sdlc_tdd

# 用自然语言回复澄清、批准或提出修订，继续推进已暂停的会话
uv run olympus session reply <run_id> "同意该规格，认证模块保持在范围之外。"
```

常用参数：`--step-mode plan_only|execute`、`--gate-policy default|interactive_minimal`、`--state-dir /path/outside/repo`、`--provider`、`--model`、`--base-url`。

### 分阶段直调 CLI

也可以逐阶段手动驱动与审计：

```bash
# Stage 1：意图对齐与 GoalSpec 冻结
uv run olympus align "Add rate limiting to the search API" --critique
uv run olympus clarify <run_id> --answer AMB-1="Per-IP sliding window"
uv run olympus approve-spec <run_id>

# Stage 2a & 2b：架构设计与任务 DAG 规划
uv run olympus design <run_id>
uv run olympus approve-design <run_id>
uv run olympus plan <run_id>
uv run olympus approve-plan <run_id>

# Stage 2c：在隔离 worktree 沙盒中执行并同步已验收改动
uv run olympus run <run_id> --apply

# 状态查询、事件回放与人工恢复
uv run olympus list
uv run olympus status <run_id>
uv run olympus events <run_id>
uv run olympus retry <run_id> <task_id> --revision <n> --hint "Fix edge case"
uv run olympus accept-risk <run_id> <task_id> --revision <n> --reason "Accepted with follow-up ticket"
```

---

## Meta-Harness：纯外部执行驱动

依据 [ADR-0002](docs/adr/0002-meta-harness-driver-and-watchdog.md) 与架构不变量 #7，Olympus4SWE 通过 `AgentDriver` 协议将确定性控制面与底层编码执行循环严格解耦——**生产代码零内置自研 Coding Agent，也不回退 `native` 循环**。运行期安全与边界保障依托确定性后置 `Diff Gate`、0-token 逃生舱预门禁以及冷启动 `Argus` / `verify_product` 验证。

- **纯外部驱动 `auto` 解析**：`stage_driver`、`worker_driver` 与 `reviewer_driver` 默认均为 `auto`，自动解析本机可用的外部执行驱动（`pi`、`opencode`、`codebuddy`、`codex` 或通过 `register_external_driver` 注册的第三方驱动）；无可用外部驱动时 fail-closed 抛出 `ExternalDriverUnavailableError`。
- **按角色异构混搭**：支持通过 CLI 参数（`--stage-driver`、`--worker-driver`、`--reviewer-driver`）或环境变量（`OLYMPUS_STAGE_DRIVER`、`OLYMPUS_WORKER_DRIVER`、`OLYMPUS_REVIEWER_DRIVER`）按角色指定 `auto`、`pi`、`opencode`、`codebuddy`、`codex` 或 `driver@model`：

```bash
uv run olympus run <run_id> \
  --worker-driver pi@gpt-4o \
  --reviewer-driver pi@claude-3-7-sonnet-latest
```

安装可选的 `Pi` 执行驱动：

```bash
npm install -g --ignore-scripts @earendil-works/pi-coding-agent
# 或通过 OLYMPUS_PI_BIN=/path/to/pi 指定可执行文件路径
```

---

## 架构与仓库结构

```text
Olympus4SWE/
├── src/olympus/
│   ├── core/          # 强类型 Pydantic 契约、SHA-256 指纹、DAG/写域校验、SQLite 存储、RunControl
│   ├── providers/     # 可插拔 LLM 注册表、粘性故障转移池、官方 OpenAI/Anthropic SDK 薄适配层
│   ├── tools/         # 强制绝对路径与输出截断的安全 ACI 文件/Shell 原语
│   ├── harness/       # 外部 AgentDriver（pi/opencode/codebuddy/codex）、DiffGate、逃生舱预门禁、worktree 沙盒、TurnReceipt
│   ├── stages/        # Stage 1 Align、Stage 2a Design、Stage 2 Orchestrate、Post-DAG Argus 与 verify_product
│   ├── graph/         # 声明式 YAML 工作流引擎与可选确定性工作流插件
│   ├── memory/        # Nyx 本地 Markdown Vault、三路混合检索、Harvester 与 Nyx Dream 复盘
│   ├── session/       # Zeus 全局控制面、Hermes 单项目总管、无头运行器与强上报路由
│   ├── skills/        # 渐进式披露 Skill 包
│   ├── web/           # FastAPI 服务、强类型 OpenAPI 契约（openapi.json）、SSE 实时流、RunSupervisor 与静态 SPA
│   └── cli/           # Typer CLI（olympus / zeus / hermes / memory / session）
├── web/               # React 19 + TypeScript + Tailwind v4 工作台源码（L1 Zeus-first + L2 Ariadne），消费生成式 OpenAPI 类型
├── tools/             # 可选独立运维工具（如 api-key-ledger 多 Key 轮换代理）
├── tests/
│   ├── unit/          # 单元、契约、架构不变量、设计系统与 Playwright 浏览器 E2E 测试
│   └── evals/         # 独立评测套件、数据集、评分器与外部 Benchmark 适配器
├── benchmarks/
│   └── blacknote/     # 跨版本纵向全生命周期基准（BlackNote Dev）评分记录与归档产物
└── docs/
    ├── ARCHITECTURE.md        # 产品架构 v2 与 v0.2.0 演进路线
    ├── architecture-v2.html   # 自包含交互式全景架构图（自动亮/暗色适配）
    ├── adr/                   # 架构决策记录（ADR-0001 .. ADR-0004）
    └── releases/              # 每版本归档的独立 HTML 产品架构与效果可视化演示（详见 v0.1.0）
```

### CI 机械守护的架构不变量

所有分层边界均由 [tests/unit/test_architecture_invariants.py](tests/unit/test_architecture_invariants.py) 与 [.github/workflows/ci.yml](.github/workflows/ci.yml) 在 CI 中自动强制检查：

- **纯净底座（`core/`）**：禁止导入同级 `olympus.*` 包、厂商 LLM SDK、Web/CLI 框架或 `tests`。
- **厂商 SDK 隔离**：仅 `src/olympus/providers/` 允许导入 `openai` 或 `anthropic`。
- **表现层解耦**：核心与运行时层严禁导入 `olympus.web`、`olympus.cli`、`fastapi`、`uvicorn` 或 `typer`。
- **评测独立性**：严格单向依赖（`tests/evals/ → src/olympus/`），生产代码绝不导入 `tests`。
- **前端契约纪律**：`web/src/` 下禁止无类型 `.js`/`.jsx` 源码；CI 自动校验 `web/src/api/schema.d.ts` 与 `src/olympus/web/static/` 与 `openapi.json` 及前端源码零漂移。
- **纯外部驱动执行**：生产代码严禁实现或回退内置 Coding Agent（`NativeDriver` / `AgentLoop`）；无可用外部驱动时 `auto` fail-closed 报错。

---

## 开发、验证与评测

### 后端质量门禁

```bash
uv run ruff check .
uv run mypy src
uv run pytest -q
```

### 前端开发（`web/`）

```bash
pnpm --dir web install --frozen-lockfile
pnpm --dir web generate:api   # 从 src/olympus/web/openapi.json 同步 TypeScript API 类型
pnpm --dir web typecheck
pnpm --dir web build          # 构建并同步静态资源至 src/olympus/web/static/
```

前端热重载开发时，在两个终端分别运行 `uv run olympus serve` 与 `pnpm --dir web dev`（详见 [web/README.md](web/README.md)）。

### 独立评测套件与纵向基准

`tests/evals/` 与生产代码严格解耦，支持离线 Mock 验证、真实 Provider 扫描及公开 Benchmark 接入（`ClarifyCodeBench`、`Ambig-SWE`、`SWE-Interact`、Harbor 交互桥接——数据集来源详见 [tests/evals/datasets/ATTRIBUTION.md](tests/evals/datasets/ATTRIBUTION.md)）：

```bash
# 仅校验数据集并估算调用上限（不调用模型）
uv run python -m tests.evals.run_eval --dry-run

# 离线脚本化 Stage 1 四类消融评测（baseline vs. critique）
uv run python -m tests.evals.run_eval --mock --variants baseline,critique

# 使用真实 Provider 运行在线评测
uv run python -m tests.evals.run_eval --live --provider openai --model gpt-4o-mini
```

跨版本全生命周期实测指标与可运行归档产物见 [benchmarks/blacknote/HISTORY.md](benchmarks/blacknote/HISTORY.md)。

---

## 相关文档与贡献指南

- **版本变更记录**：[CHANGELOG.md](CHANGELOG.md)
- **版本架构与效果可视化**：[docs/releases/v0.1.0/](docs/releases/v0.1.0/README.md) *（每个版本均归档一版独立 HTML 产品架构与基准对比演示）*
- **产品架构 v2 与 `v0.2.0` 演进路线**：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- **交互式全景架构图**：[docs/architecture-v2.html](docs/architecture-v2.html) *（独立自包含 HTML，无外部 CDN，自动亮/暗色适配）*
- **架构决策记录（ADR）**：
  - [ADR-0002：Meta-Harness `AgentDriver` 接缝与后置 `Diff Gate`](docs/adr/0002-meta-harness-driver-and-watchdog.md) *（历史文档；LLM Watchdog 已于 `v0.1.0` 移除）*
  - [ADR-0003：务实自研/选型边界（FastAPI + OpenAPI、统一 React/TS SPA 与官方 SDK 适配）](docs/adr/0003-pragmatic-foundation-fastapi-react-sdks.md)
- **核心领域术语表**：[GLOSSARY.md](GLOSSARY.md)
- **仓库技术指南与不变量**：[AGENTS.md](AGENTS.md)
- **团队协作与贡献流程**：[CONTRIBUTING.md](CONTRIBUTING.md)
- **前端工作台开发说明**：[web/README.md](web/README.md)

## 许可证

MIT License — 详见 [LICENSE](LICENSE)。

<p align="center">
  <img src="web/src/assets/favicon.svg" width="64" height="64" alt="Olympus4SWE logo" />
</p>

<h1 align="center">Olympus4SWE</h1>

<p align="center">
  <a href="https://github.com/kyrie21z/Olympus4SWE/actions/workflows/ci.yml?query=branch%3Amain+event%3Apush"><img src="https://github.com/kyrie21z/Olympus4SWE/actions/workflows/ci.yml/badge.svg?branch=main&amp;event=push" alt="CI" /></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-3.13%2B-3776AB?logo=python&amp;logoColor=white" alt="Python 3.13+" /></a>
  <a href="web/package.json"><img src="https://img.shields.io/badge/TypeScript-7-3178C6?logo=typescript&amp;logoColor=white" alt="TypeScript 7" /></a>
  <a href="https://github.com/kyrie21z/Olympus4SWE/actions/workflows/ci.yml?query=branch%3Amain"><img src="https://img.shields.io/github/check-runs/kyrie21z/Olympus4SWE/main?nameFilter=browser&amp;label=Browser%20tests" alt="Browser tests" /></a>
  <a href="docs/releases/v0.5.0/README.md"><img src="https://img.shields.io/badge/Version-v0.5.0-teal" alt="Version v0.5.0" /></a>
</p>

<p align="center">
  <strong>保护人类注意力，凭独立验货交付。</strong><br />
  <code>v0.5.0</code> · <strong>单 Zeus 对话框多项目真并发</strong> · 左侧实时舞台（多体讨论剧场 ↔ 双态动态拓扑）· <code>Rail → Fence</code> 确定性物理护栏
</p>

<p align="center">
  <a href="#核心架构跃迁v050">核心架构</a> ·
  <a href="#可见信任与防死锁验货体系">独立验货体系</a> ·
  <a href="#v050-实机验收背书">实机验收</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="docs/releases/v0.5.0/README.md">v0.5.0 发布归档</a> ·
  <a href="docs/GUIDE.md">技术手册</a>
</p>

<p align="center">
  <img src="docs/assets/v0.5.0/multiproject-dock-live.png" width="100%" alt="Olympus4SWE v0.5.0 单 Zeus 对话框多项目并发裁决 Dock 分组筛选与左侧多体讨论剧场" />
</p>

Olympus4SWE **不是又一个内置 Coding Agent，也不是把强模型绑死在静态 YAML 流水线上的状态机框架**。它是一套**驱动中立的多项目软件工程控制面**：用一个 **Zeus 对话框并发调度多个独立项目**，在左侧实时执行舞台上透明呈现**多体讨论剧场**与**双态动态进度拓扑**，把 Zeus 与 Hermes 统一运行在**原生持久 CLI + 标准 MCP** 上，以 **`pi` + `antigravity (ACP)` 一等公民双通道**调度隔离 `git worktree` 中的外部执行 Agent，并用**确定性物理护栏**（`benchmark_guard`、`Test-Diff` 审计、`os_bwrap` 独立冷启动验货、2 轮止损裁决、多库统一冷对账）与**纯本地 Markdown 资产底座（Nyx）**建立可审计的工程信任。

---

## 核心架构跃迁（`v0.5.0`）

- **单 Zeus 对话框多项目真并发（`#631` + `#633`）**：缩容 `ZeusMcpBridge._exec_lock` 至轻量元数据同步，引入 per-home `ProjectHermesBridgeRunner` 为每个项目维护独立异步车道；`RunStore` / `GlobalStore` 按 `db_path` 分片写锁 + 指数退避重试（8 线程写压测与真机双项目并行均 **`0`** 次 `database is locked`）；`RunSupervisor` 默认 **`12`** 并发池；`zeus_service` 细粒度同步锁 + 前端多项目并发裁决 Dock 分组筛选（`All` / 单项目胶囊 + 阶段徽标，拍板零串台）与左舞台项目切换器（切换不丢中央草稿）。
- **Orca 风格多体讨论剧场 & 双区实时舞台（`v0.4.2`, `#629`）**：四方需求对齐（`four_agent_align`）通过确定性投影驱动左侧实时执行舞台——大屏默认展开、一键折叠；队长与三专员按 FIFO 不抢话顺序发言并绘制 Round 2 有向交叉挑刺 SVG 连线，纯旁路播放绝不阻塞中央拍板；规格冻结交棒后自动从「讨论剧场」无缝切换至「执行拓扑」。
- **双态动态进度拓扑（`v0.4.1`, `#628`）**：Hermes 新增声明式 `update_plan` MCP 工具，并通过 `spawn_worker(plan_step_id)` 将虚线计划节点原地充血为实线 MCP 事实节点，尾端永久铆接确定性 `Test-Diff 审计 & Argus 独立验货 → L0 交付` 护栏，与 Zeus 主屏交棒进度卡同源联动。
- **统一多项目崩溃冷对账 & `Rail → Fence` 物理护栏**：服务重启统一冷对账 `global.db` 与全部项目库，遭遇 `pkill -9` 后孤儿 `running` 编排/工兵/委派全部归零、`clarify = 0`，异常库经 `failed_dbs` 显式告警；延续 `v0.4.0` 纯外部驱动（`pi` + `antigravity ACP` 双一等公民、零内置 Coding Agent）、`Test-Diff` 审计、`benchmark_guard` 与 Nyx 纯本地 Markdown 资产底座。

<p align="center">
  <img src="docs/assets/v0.5.0/architecture-v05-overview.png" width="100%" alt="Olympus4SWE v0.5.0 单 Zeus 对话框多项目并发控制面与双区实时舞台数据流图" />
</p>

> 完整交互式离线架构图与演进对比页（支持亮/暗色与层级筛选，零 CDN 直接本地打开）：**[architecture-v05.html](docs/releases/v0.5.0/architecture-v05.html)** · **[v04-to-v05-evolution.html](docs/releases/v0.5.0/v04-to-v05-evolution.html)**

---

## 可见信任与防死锁验货体系

> **工程铁律：干活的人绝不能自己给自己打满分。**

1. **四体多体讨论剧场与冻结验货单（`GoalSpec`）**：开工前由四方多体讨论（左侧剧场透明回放、单状态源防漂移）与人类拍板锁定 SHA-256 哈希与 `out_of_scope` 边界，写代码 Agent **只读禁改**。
2. **`Test-Diff` 审计门禁（`extract_test_diff_audit`）**：确定性解析每轮测试变更——**允许按新规格合理更新过时测试、严禁静默删改或弱化断言**，并将证据直注独立验货员，根除“改测试凑绿灯”。
3. **`os_bwrap` 隔离冷启动独立 Argus 真跑验货**：零共享对话历史，在独立沙盒内拉起真服务、真实接口与 Playwright 浏览器验货，产出实机截图与脱敏日志；支持多项目并行运行多路 Argus 互不干扰。
4. **L0 0 点击逐条打勾 + 2 轮止损三选项裁决 + 多库统一冷对账**：交付卡在 L0 首屏 0 点击直接展开逐条验收结论；连续 2 轮红牌自动触发 **Zeus 三选项止损裁决卡**；多项目并行遭遇 `pkill -9` 重启时自动统一冷对账清理全部幽灵 `running` 态且零虚假 `clarify` 卡。

<details>
<summary><strong>点击展开实机视图：左舞台多项目切换 · 双态动态进度拓扑 · 多体讨论交叉挑刺剧场</strong></summary>

<br />

![v0.5.0 左侧实时执行舞台多项目切换与活跃工兵并发拓扑](docs/assets/v0.5.0/left-stage-switch-live.png)

| 双态动态进度拓扑（实线 MCP 事实 + 虚线计划 + 尾端护栏） | Orca 风格多体讨论剧场（FIFO 不抢话 + Round 2 交叉挑刺弧） |
| :---: | :---: |
| ![v0.4.1 双态动态进度拓扑](docs/assets/v0.5.0/dual-layer-topology-inflight.png) | ![v0.4.2 多体讨论交叉挑刺剧场](docs/assets/v0.5.0/deliberation-theater-cross-critique.png) |

</details>

---

## `v0.5.0` 实机验收背书

以下结果均来自发布前的零剧透真机端到端验收（全程锁定 `pi / gemini-helium (thinking_level=high)` 零降档；`ruff` 0 / `mypy` 0 / 架构不变量 `16/16` / 后端测试模块 **`117`** 个 + 前端单测 **`111/111`** / GitHub CI **`11/11`** 全绿；完整明细见 [CHANGELOG.md](CHANGELOG.md) 与 [v0.5.0 发布归档](docs/releases/v0.5.0/README.md)）：

| 验收维度 | 真实场景 | `v0.5.0` 实测结果 |
| :--- | :--- | :--- |
| **单框双项目真并发 (`v0.5.0`)** | 同一 Zeus 线程连续派发 BlackNote F3（收藏夹）+ F5（编辑/草稿） | 非阻塞秒级派工（`19.57s` / `12.05s`）；双项目墙钟真实重叠 **`484.36s`**，4 名 Hephaestus 工兵并行重叠 **`103.5s`**，双 `os_bwrap` Argus 并发重叠 **`~129s`** |
| **双仓独立验货交付 (`v0.5.0`)** | F3 与 F5 在隔离 worktree 同步实现并冷启动验货 | F3 经 Argus R1 捕 HTTP 500 竞态 → 自动 R2 **`PASS`（`103/103`）**；F5 Argus R1 **`PASS`（`99/99`）**；跨项目串台 = **`0`**、`database is locked` = **`0`**、Forensic = **`0`** |
| **多项目 Dock & 左舞台 (`v0.5.0`)** | 双项目同屏待裁决拍板 + 并发期间左舞台切项目 | `All (2)` / 单项目分组胶囊拍板 Project A 后 Project B `updated_at` 零变化；左舞台切换 F3/F5 完整保留中央输入框草稿 |
| **双项目 `pkill -9` 冷对账 (`v0.5.0`)** | 双项目同时 `running`（runs + workers + delegations）下强杀重启 | 孤儿 `running_runs` / `running_workers` / `running_delegations` 全部归零，`clarify = 0`，`failed_dbs = []`，重启期间 `database is locked = 0` |
| **讨论剧场 + 双态拓扑 (`v0.4.1+v0.4.2`)** | BlackNote F2（评论楼中楼 + 双栏详情页）全流程 | **`4/4 PASS`**：9 条 Round 2 挑刺弧无遮挡；Hermes 自主调用 `update_plan` 4 次并原地充血、交棒自动切拓扑；Argus R1 抓窄屏重叠 → R2 **`PASS`（`85/85`）** |

---

## 快速开始

需要 **Python 3.13+**、[`uv`](https://docs.astral.sh/uv/)、**Git**，以及已安装的外部 Coding Agent CLI（推荐一等公民 **`pi`** 或 **`antigravity (agy)`**；无需安装 Node 即可直接运行内置 Web 工作台）。

```bash
git clone https://github.com/kyrie21z/Olympus4SWE.git
cd Olympus4SWE
uv sync --locked
uv run olympus serve
```

浏览器打开 **`http://127.0.0.1:8765`** 进入 **Zeus 跨项目工作台**（左侧实时执行舞台大屏默认展开，支持多项目切换与一点击穿至 **Ariadne L2 动态执行图**）。常用 CLI：

```bash
uv run olympus zeus ask "给当前仓库实现一个带幂等校验与完整测试的新接口"
uv run olympus verify status --project my-app     # 查看仓外 specs / receipts / bwrap 隔离状态
uv run olympus memory search "历史教训"           # 检索 Nyx 本地 Markdown 资产
```

> 驱动配置、无头会话（`olympus session`）、7 条 CI 机械架构不变量与目录结构详见 **[docs/GUIDE.md](docs/GUIDE.md)**。

---

## 版本演进与文档

| 版本 | 状态 | 核心里程碑 |
| :--- | :---: | :--- |
| **`v0.1.0`** | 已发布 | 确定性 SDLC 控制面与单项目工作流执行底座（[归档](docs/releases/v0.1.0/README.md)） |
| **`v0.2.0`** | 已发布 | 完整多层架构：纯外部驱动、Zeus + Hermes、Nyx 资产底座、双层前端工作台（[归档](docs/releases/v0.2.0/README.md)） |
| **`v0.3.0`** | 已发布 | 端到端实机验证闭环与 Hermes 原生持久 CLI + MCP 控制面（[归档](docs/releases/v0.3.0/README.md)） |
| **`v0.4.0`** | 已发布 | `Rail → Fence`、Zeus/Hermes 统一 CLI+MCP、`pi` + `antigravity (ACP)` 双通道、L0 0 点击清单 + `Test-Diff` + 2 轮止损与 `-9,269` 行物理减法（[归档](docs/releases/v0.4.0/README.md)） |
| **`v0.5.0`** | **当前正式版** | **单 Zeus 对话框多项目真并发**（非阻塞 per-project 车道、分片 SQLite 写锁、12 并发池、统一多库冷对账、零串台 Dock）+ **`v0.4.1` 双态动态拓扑** + **`v0.4.2` Orca 多体讨论剧场与双区实时舞台**（[归档](docs/releases/v0.5.0/README.md)） |

- [CHANGELOG.md](CHANGELOG.md) · [docs/releases/v0.5.0/](docs/releases/v0.5.0/README.md) · [docs/GUIDE.md](docs/GUIDE.md) · [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- [AGENTS.md](AGENTS.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [GLOSSARY.md](GLOSSARY.md) · MIT [LICENSE](LICENSE)

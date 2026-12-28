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
  驱动中立的多项目软件工程控制面：一个 Zeus 对话框并发调度多个项目，以确定性物理护栏完成隔离施工与独立复验。
</p>

<p align="center">
  <a href="#核心架构">核心架构</a> ·
  <a href="#实机演示">实机演示</a> ·
  <a href="#独立验货护栏">独立验货</a> ·
  <a href="#v050-真机实测成绩">实测成绩</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="docs/GUIDE.md">技术手册</a>
</p>

<p align="center">
  <img src="docs/assets/v0.5.0/architecture-v05-overview.png" width="100%" alt="Olympus4SWE v0.5.0 单对话框多项目并发控制面架构总览" />
</p>

> 离线交互式架构与演进对比页（零 CDN，浏览器直接打开）：**[v0.5.0 架构全览](docs/releases/v0.5.0/architecture-v05.html)** · **[v0.4 → v0.5 演进对比](docs/releases/v0.5.0/v04-to-v05-evolution.html)**

---

## 核心架构

Olympus4SWE 不内置自研 Coding Agent，也不把强模型锁死在静态 YAML 流水线上；它通过原生持久 CLI + 标准 MCP 统一编排 **`pi`** 与 **`antigravity (ACP)`** 等外部执行引擎，把工程边界交给确定性代码：

- **一个对话框并发管多个项目**：同一 Zeus 会话连续派发多项目任务并秒级返回，各项目在独立 Hermes 车道、隔离 `git worktree` 与分片 SQLite 中真正并行，强杀重启自动冷对账。
- **执行过程全程透明**：大屏左侧实时舞台同步呈现「四方多体讨论剧场」与「双态动态进度拓扑」，规格冻结后自动切换，随时切项目查看且不丢失中央草稿。
- **干活的人绝不自评**：写代码 Agent 无法修改冻结验收单，交付前必过防偷改测试审计与隔离冷启动独立验货，并用本地 Markdown 经验库（Nyx）持续记录项目决策与踩坑。

---

## 实机演示

### 1. 一个对话框同时管多个项目

> **看点**：`①` 左舞台一键切换不同项目视图 · `②` 中央 Dock 按项目胶囊分组拍板，审批 A 绝不误触 B · `③` 底部单框持续派工，切换项目不丢草稿。

<p align="center">
  <img src="docs/assets/v0.5.0/multiproject-dock-showcase.png" width="100%" alt="Olympus4SWE v0.5.0 单 Zeus 对话框多项目并发裁决 Dock 与左侧实时舞台" />
</p>

### 2. 过程完全透明：多体讨论剧场 ↔ 双态动态拓扑

**对齐阶段 · 四体多体讨论剧场**

> **看点**：四方专家在左侧舞台按序发言并绘制 Round 2 有向交叉挑刺，过程透明可回放，中央对话保持聚焦不刷屏。

<p align="center">
  <img src="docs/assets/v0.5.0/deliberation-theater-cross-critique.png" width="100%" alt="Olympus4SWE 四体多体讨论剧场与 Round 2 交叉挑刺视图" />
</p>

**执行阶段 · 双态动态进度拓扑**

> **看点**：实线展示正在运行的真实工兵，虚线展示后续计划，最右侧永久铆接「Test-Diff 审计 & Argus 独立验货 → L0 交付」必过护栏。

<p align="center">
  <img src="docs/assets/v0.5.0/dual-layer-topology-inflight.png" width="100%" alt="Olympus4SWE 双态动态进度拓扑：实线事实、虚线计划与尾端必过护栏" />
</p>

### 3. 真实持续打磨交付的旗舰产物：BlackNote

> **看点**：这款极简黑白 CS/AI 技术笔记应用的双栏详情与楼中楼评论（F2）、自定义收藏夹（F3）、笔记编辑与草稿（F5），均由 Olympus4SWE 并发开发并经 Argus 独立验货交付（旗舰产物实测 **`118/118`** 全通）。

<p align="center">
  <img src="docs/assets/v0.5.0/flagship-blacknote-showcase.png" width="100%" alt="Olympus4SWE 真实交付旗舰产物 BlackNote：首页收藏夹分类与双栏详情楼中楼评论" />
</p>

---

## 独立验货护栏

> **工程铁律：干活的人绝不能自己给自己打满分。**

1. **冻结验收单（`GoalSpec`）**：开工前由人类拍板锁定需求范围与 SHA-256 哈希，开发 Agent 只读禁改。
2. **防偷改测试（`Test-Diff`）**：确定性审计每轮测试改动——允许按新规格合理更新旧测试，严禁静默删改或弱化断言。
3. **隔离冷启动验货（Argus）**：在 `os_bwrap` 沙盒内零共享上下文拉起真服务与浏览器验货，支持多项目并行复验。
4. **L0 零点击清单与 2 轮止损**：交付卡首屏直接逐条打勾；连续两轮红牌自动停止空转，交由人类三选项裁决。

---

## `v0.5.0` 真机实测成绩

发布前全程锁定 `pi / gemini-helium (high)` 零降档真机验收，GitHub Actions **`11/11`** 全绿（`ruff` 0 / `mypy` 0 / 架构不变量 `16/16` / 前端单测 `111/111`）：

| 检验维度 | 实测结果 | 核心事实 |
| :--- | :---: | :--- |
| **单框双项目真并发** | **`484s`** 墙钟重叠 | 同框秒级派发 BlackNote F3 + F5，4 名工兵与双路 `os_bwrap` Argus 同步并行 |
| **高并发存储零锁冲突** | **`0`** 次锁报错 | 分片写锁与指数退避，压测与双项目真机并行全程无 `database is locked` |
| **多项目隔离与零串台** | **`0`** 串台 · **`0`** 异常 | Dock 拍板项目 A 对项目 B 零触碰；左舞台切项目完整保留中央草稿 |
| **双项目强杀崩溃冷对账** | **`0`** 孤儿 · **`0`** 假弹窗 | 运行中 `pkill -9` 重启自动多库对账，孤儿运行态全部清零 |
| **两轮零剧透真机考卷** | **`9 / 9`** 全通 | 覆盖讨论剧场、双态拓扑与双项目并发；旗舰产物 BlackNote **`118/118`** 实测通过 |

> 完整验收档案、底层并发锁设计与实现细节见 **[v0.5.0 发布归档](docs/releases/v0.5.0/README.md)**、**[CHANGELOG.md](CHANGELOG.md)** 与 **[docs/GUIDE.md](docs/GUIDE.md)**。

---

## 快速开始

需要 **Python 3.13+**、[`uv`](https://docs.astral.sh/uv/)、**Git**，以及至少一个外部 Coding Agent CLI（推荐 **`pi`** 或 **`antigravity (agy)`**；无需安装 Node 即可直接运行内置 Web 工作台）。

```bash
git clone https://github.com/kyrie21z/Olympus4SWE.git
cd Olympus4SWE
uv sync --locked
uv run olympus serve
```

浏览器打开 **`http://127.0.0.1:8765`** 进入 Zeus 跨项目工作台。常用 CLI：

```bash
uv run olympus zeus ask "给当前仓库实现一个带幂等校验与完整测试的新接口"
uv run olympus verify status --project my-app     # 查看仓外 specs / receipts / bwrap 隔离状态
uv run olympus memory search "历史教训"           # 检索 Nyx 本地 Markdown 经验库
```

---

## 版本演进与文档

| 版本 | 状态 | 核心里程碑 |
| :--- | :---: | :--- |
| **`v0.1.0`** | 已发布 | 确定性 SDLC 控制面与单项目工作流执行底座（[归档](docs/releases/v0.1.0/README.md)） |
| **`v0.2.0`** | 已发布 | 纯外部驱动、Zeus + Hermes、Nyx 本地资产底座与双层 Web 工作台（[归档](docs/releases/v0.2.0/README.md)） |
| **`v0.3.0`** | 已发布 | 端到端实机验证与 Hermes 原生持久 CLI + MCP 控制面（[归档](docs/releases/v0.3.0/README.md)） |
| **`v0.4.0`** | 已发布 | `Rail → Fence` 物理护栏、`pi` + `antigravity (ACP)` 双通道、`Test-Diff` 审计与 `-9,269` 行物理减法（[归档](docs/releases/v0.4.0/README.md)） |
| **`v0.5.0`** | **当前正式版** | 单 Zeus 对话框多项目真并发、分片零锁存储、统一崩溃冷对账、多体讨论剧场与双态动态拓扑（[归档](docs/releases/v0.5.0/README.md)） |

- [CHANGELOG.md](CHANGELOG.md) · [docs/releases/v0.5.0/](docs/releases/v0.5.0/README.md) · [docs/GUIDE.md](docs/GUIDE.md) · [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- [AGENTS.md](AGENTS.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [GLOSSARY.md](GLOSSARY.md) · MIT [LICENSE](LICENSE)

<p align="center">
  <img src="web/src/assets/favicon.svg" width="64" height="64" alt="Olympus4SWE logo" />
</p>

<h1 align="center">Olympus4SWE</h1>

<p align="center">
  <a href="https://github.com/kyrie21z/Olympus4SWE/actions/workflows/ci.yml?query=branch%3Amain+event%3Apush"><img src="https://github.com/kyrie21z/Olympus4SWE/actions/workflows/ci.yml/badge.svg?branch=main&amp;event=push" alt="CI" /></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-3.13%2B-3776AB?logo=python&amp;logoColor=white" alt="Python 3.13+" /></a>
  <a href="web/package.json"><img src="https://img.shields.io/badge/TypeScript-7-3178C6?logo=typescript&amp;logoColor=white" alt="TypeScript 7" /></a>
  <a href="https://github.com/kyrie21z/Olympus4SWE/actions/workflows/ci.yml?query=branch%3Amain"><img src="https://img.shields.io/github/check-runs/kyrie21z/Olympus4SWE/main?nameFilter=browser&amp;label=Browser%20tests" alt="Browser tests" /></a>
  <a href="docs/releases/v0.4.0/README.md"><img src="https://img.shields.io/badge/Version-v0.4.0-orange" alt="Version v0.4.0" /></a>
</p>

<p align="center">
  <strong>保护人类注意力，凭独立验货交付。</strong><br />
  <code>v0.4.0</code> · <strong>Rail → Fence</strong>（从静态轨道转向确定性物理护栏）· 统一持久 CLI + MCP 控制面与可见信任
</p>

<p align="center">
  <a href="#核心架构跃迁v040">核心架构</a> ·
  <a href="#可见信任与防死锁验货体系">独立验货体系</a> ·
  <a href="#v040-实机验收背书">实机验收</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="docs/releases/v0.4.0/README.md">v0.4.0 发布归档</a> ·
  <a href="docs/GUIDE.md">技术手册</a>
</p>

<p align="center">
  <img src="docs/assets/v0.4.0/zeus-l0-checklist.png" width="100%" alt="Olympus4SWE v0.4.0 L0 首屏 0 点击逐条打勾验收清单与黄牌建议" />
</p>

Olympus4SWE **不是又一个内置 Coding Agent，也不是把强模型绑死在静态 YAML 流水线上的状态机框架**。它是一套**驱动中立的软件工程控制面**：把 Zeus 与 Hermes 统一运行在**原生持久 CLI + 标准 MCP** 上，以 **`pi` + `antigravity (ACP)` 一等公民双通道**调度隔离沙盒中的外部执行 Agent，用**确定性物理护栏**（`benchmark_guard`、`Test-Diff` 审计、`os_bwrap` 独立冷启动验货、2 轮止损裁决）与**纯本地 Markdown 资产底座（Nyx）**建立可审计的工程信任——90% 时间保持安静，首屏 0 点击可见逐条实跑验货结论，按需一点击穿到全量现场。

---

## 核心架构跃迁（`v0.4.0`）

- **范式跃迁：`Rail → Fence`（物理减法净删 `-9,269` 行）**：默认自然语言路由切换为 **Markdown Skills 软引导 + 确定性物理原语**（`benchmark_guard` SHA-256 语料锁与自动 `keep/revert` 爬坡护栏、`Test-Diff` 审计门禁、`os_bwrap` 隔离沙盒 Argus），旧静态 YAML 流水线降级为显式 opt-in；完整保留**四角色多体讨论（`spec_deliberate`）**并收口单状态源防漂移，同时净删 `-9,269` 行（`+635 / -9,904`）平行旧验证栈。
- **控制面统一：原生持久 CLI + 标准 MCP**：Zeus 与 Hermes 全面运行在原生持久 CLI 会话与标准 MCP 工具之上，告别无状态全量历史重发——6 轮连续对话实测 `0` 断流，Turn 4–6 Prompt Cache 命中率 **`92.6%–93.5%`**，首轮后未缓存输入 Token 下降 **`58%–82%`**。
- **双一等公民外部驱动（零内置 Coding Agent）**：严守驱动中立（无 `NativeDriver` / `AgentLoop`，无可用外部驱动时 fail-closed），外部执行聚焦 **`pi` + `antigravity (ACP)` 一等公民双通道**（`6/6` `DriverCapabilities` 能力对齐、支持可选配额回退、严禁静默降档 `thinking_level`，均已双轮实机等价验通；同时兼容 `codex`、`opencode`、`codebuddy`、`claude_code`、`zcode`）。
- **L2 诸神殿动态执行图 & In-Flight 实时可观测性**：由真实运行事件生长 `Zeus → Hermes → Hephaestus Workers → Argus Rounds` 四列拓扑；运行中自动橙框聚焦当前活跃执行节点，`1440×900` 首屏直露实时工具动作、`benchmark_guard` 进度与按角色聚合的 Token/耗时（`0 Unclassified`）。
- **纯本地资产底座（Nyx）**：个人偏好、项目说明、踩坑教训（`lessons/`）与仓外精简验证底座（`specs/`、`receipts/`、`artifacts/`、`LaunchCard`）全部以本地 Markdown/文件落盘 `$OLYMPUS_HOME`，零云端强绑，支持三路混合召回与离线 `Nyx Dream` 复盘。

<p align="center">
  <img src="docs/assets/v0.4.0/architecture-v04-overview.png" width="100%" alt="Olympus4SWE v0.4.0 Rail → Fence 五层解耦全景架构图" />
</p>

> 完整交互式离线架构图与演进对比页（支持亮/暗色与层级筛选，零 CDN 直接本地打开）：**[architecture-v04.html](docs/releases/v0.4.0/architecture-v04.html)** · **[v03-to-v04-evolution.html](docs/releases/v0.4.0/v03-to-v04-evolution.html)**

---

## 可见信任与防死锁验货体系

> **工程铁律：干活的人绝不能自己给自己打满分。**

1. **冻结验货单（`GoalSpec`）**：开工前由四角色多体讨论（单状态源防漂移）与人类拍板锁定 SHA-256 哈希与 `out_of_scope` 边界，写代码 Agent **只读禁改**。
2. **`Test-Diff` 审计门禁（`extract_test_diff_audit`）**：确定性解析每轮测试变更——**允许按新规格合理更新过时测试、严禁静默删改或弱化断言**，并将证据直注独立验货员，根除“改测试凑绿灯”。
3. **`os_bwrap` 隔离冷启动独立 Argus 真跑验货**：零共享对话历史，在独立沙盒内拉起真服务、真实接口与 Playwright 浏览器验货，产出实机截图与脱敏日志；沙盒连不上的外部依赖诚实标黄交人确认。
4. **L0 0 点击逐条打勾 + 2 轮止损三选项裁决 + 启动冷对账**：交付卡在 L0 首屏 0 点击直接展开逐条验收结论；连续 2 轮红牌（`pass` 自动清零计数）触发 **Zeus 三选项止损裁决卡**（解锁再修 1 轮 / 暂停人工接管 / 终止交付）；服务遭遇 `pkill -9` 异常重启时自动冷对账清理幽灵 `running` 态且零虚假 `clarify` 卡。

<details>
<summary><strong>点击展开实机视图：L2 诸神殿动态执行图 · 2 轮止损三选项裁决卡 · In-Flight 实时聚焦</strong></summary>

<br />

![L2 诸神殿四列动态事件执行图与按角色聚合 Token](docs/assets/v0.4.0/l2-dynamic-graph.png)

| 2 轮止损自动弹 Zeus 三选项裁决卡 | 运行中 In-Flight 活跃节点聚焦与首屏检视 |
| :---: | :---: |
| ![Zeus 2 轮止损三选项裁决卡](docs/assets/v0.4.0/zeus-stop-loss-card.png) | ![In-Flight 运行中实时聚焦](docs/assets/v0.4.0/inflight-live-focus.png) |

</details>

---

## `v0.4.0` 实机验收背书

以下结果均来自 `v0.4.0` 发布前的四层零剧透实机验收（`ruff` 0 / `mypy` 0 / 架构不变量 `16/16` / 前端 `tsc` 0 错误 / 后端测试模块增至 `111` 个 / GitHub CI `11/11` 全绿；完整明细见 [CHANGELOG.md](CHANGELOG.md) 与 [v0.4.0 发布归档](docs/releases/v0.4.0/README.md)）：

| 验收维度 | 真实场景 | `v0.4.0` 实测结果 |
| :--- | :--- | :--- |
| **0→1 跨栈新项目 (`T1`)** | `snippet-vault`（FastAPI + SQLite + 原生前端） | 四体讨论收敛 `7` 冲突（`0` 双账本漂移）；`63/63` pytest；Argus `os_bwrap` **`11/11 PASS`**（`10` 截图 + `3` 日志）；L2 遥测 `610,097 tok`（`0 Unclassified`） |
| **缺陷修复 (`T2`)** | `blacknote-v2` 标签空白归一化与通配符缺陷 | Hermes 精准定位修复并补测；`69/69` 测试通过 + Argus `os_bwrap` Round 1 **`PASS`** |
| **性能爬坡 (`T3`)** | 零剧透优化 `markdown.js` 吞吐（未提工作流名） | 自主驱动 `benchmark_guard` 连续 `3` 轮 `keep`：**`7.405 ms → 5.122 ms`（`-30.83%` / `~1.45×`）** + 3,000 例差分 fuzzing `TOTAL_DIFFS=0` **`PASS`** |
| **`Test-Diff` 放行 & 拦截 (`T4a/T4b`)** | 规格变更合理更新测试 vs. 偷松断言造假绿灯 | `T4a` **`9/9 PASS`**（零误报死锁）；`T4b` 精确捕获被删断言，2 轮红牌 `100%` 触发 Zeus 三选项止损裁决卡 |
| **冷对账 · 持久会话 · 双驱动** | `pkill -9` 强杀重启 / 6 轮 Zeus 对话 / `pi` vs `antigravity` | 僵尸 `running` **`2 → 0`**（`0` 假 `clarify`）；Zeus 缓存命中 **`92.6%–93.5%`**（uncached `-81.9%`）；`pi` 与 `antigravity (ACP)` 双通道双轮等价验通；前端 Forensic **`0`** 错误 |

---

## 快速开始

需要 **Python 3.13+**、[`uv`](https://docs.astral.sh/uv/)、**Git**，以及已安装的外部 Coding Agent CLI（推荐一等公民 **`pi`** 或 **`antigravity (agy)`**；无需安装 Node 即可直接运行内置 Web 工作台）。

```bash
git clone https://github.com/kyrie21z/Olympus4SWE.git
cd Olympus4SWE
uv sync --locked
uv run olympus serve
```

浏览器打开 **`http://127.0.0.1:8765`** 进入 **Zeus 跨项目工作台**（支持一点击穿至 **Ariadne L2 动态执行图**）。常用 CLI：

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
| **`v0.4.0`** | **当前正式版** | **`Rail → Fence`**、Zeus/Hermes 统一 CLI+MCP、`pi` + `antigravity (ACP)` 双通道、L0 0 点击清单 + `Test-Diff` + 2 轮止损、L2 动态图与 `-9,269` 行物理减法（[归档](docs/releases/v0.4.0/README.md)） |
| **`v0.4.1` / `v0.5.0`** | 演进路线 | `v0.4.1` 双态动态进度拓扑（实线 MCP 事实 + 虚线计划轨迹）→ `v0.5.0` 单对话多项目并发开发 |

- [CHANGELOG.md](CHANGELOG.md) · [docs/releases/v0.4.0/](docs/releases/v0.4.0/README.md) · [docs/GUIDE.md](docs/GUIDE.md) · [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- [AGENTS.md](AGENTS.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [GLOSSARY.md](GLOSSARY.md) · MIT [LICENSE](LICENSE)

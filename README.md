<p align="center">
  <img src="web/src/assets/favicon.svg" width="64" height="64" alt="Olympus4SWE logo" />
</p>

<h1 align="center">Olympus4SWE</h1>

<p align="center">
  <a href="https://github.com/kyrie21z/Olympus4SWE/actions/workflows/ci.yml?query=branch%3Amain+event%3Apush"><img src="https://github.com/kyrie21z/Olympus4SWE/actions/workflows/ci.yml/badge.svg?branch=main&amp;event=push" alt="CI" /></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-3.13%2B-3776AB?logo=python&amp;logoColor=white" alt="Python 3.13+" /></a>
  <a href="web/package.json"><img src="https://img.shields.io/badge/TypeScript-7-3178C6?logo=typescript&amp;logoColor=white" alt="TypeScript 7" /></a>
  <a href="https://github.com/kyrie21z/Olympus4SWE/actions/workflows/ci.yml?query=branch%3Amain"><img src="https://img.shields.io/github/check-runs/kyrie21z/Olympus4SWE/main?nameFilter=browser&amp;label=Browser%20tests" alt="Browser tests" /></a>
  <a href="docs/releases/v0.6.0/README.md"><img src="https://img.shields.io/badge/Version-v0.6.0-teal" alt="Version v0.6.0" /></a>
</p>

<p align="center">
  <strong>保护人类注意力，凭独立验货交付，让经验跨轮自动生效。</strong><br />
  驱动中立的多项目软件工程控制面：一个克制聚焦的 Zeus 对话框并发调度多个项目，以确定性物理护栏完成隔离施工、独立复验与 Nyx 跨轮避坑闭环。
</p>

<p align="center">
  <a href="#核心架构">核心架构</a> ·
  <a href="#实机演示">实机演示</a> ·
  <a href="#独立验货护栏">独立验货</a> ·
  <a href="#v060-真机实测成绩">实测成绩</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="docs/GUIDE.md">技术手册</a>
</p>

<p align="center">
  <img src="docs/assets/v0.6.0/architecture-v06-overview.png" width="100%" alt="Olympus4SWE v0.6.0 全景架构：Nyx 跨轮上下文闭环、Olympus Council B1 议会剧场与 L0 对称浮层工作台" />
</p>

> 离线交互式架构与演进对比页（零 CDN，浏览器直接打开）：**[v0.6.0 架构全览](docs/releases/v0.6.0/architecture-v06.html)** · **[v0.5 → v0.6 演进对比](docs/releases/v0.6.0/v05-to-v06-evolution.html)**

---

## 核心架构

Olympus4SWE 不内置自研 Coding Agent，也不把强模型锁死在静态 YAML 流水线上；它通过原生持久 CLI + 标准 MCP 统一编排 **`pi`** 与 **`antigravity (ACP)`** 等外部执行引擎，把工程边界与跨轮经验沉淀交给确定性代码：

- **L0 极简顶栏与左右对称浮层克制**：默认聚焦中央 Zeus 对话流与多项目分组裁决 Dock，左「实时舞台」与右「项目上下文 & Nyx 经验抽屉」平时折叠为对称微胶囊，按需展开且不打断草稿，同时支持亮/暗双主题。
- **Olympus Council B1 浮雕圆桌剧场 ↔ 双态动态拓扑**：四方需求对齐升级为古希腊铜版浮雕圆章（`Captain` / `Researcher` / `Logician` / `Critic`）圆桌剧场与 Round 2 脉冲交叉挑刺弧线，规格冻结后无缝切至实线事实 + 虚线计划的双态执行拓扑。
- **Nyx 跨轮确定性闭环（干活的人绝不自评，踩过的坑不再重踩）**：每次独立验货通过后确定性沉淀项目交付与 `argus_red_to_green` 教训卡；下一轮四体需求对齐自动注入受控 `<= 2,000` 字符的 Nyx 上下文（当前项目新鲜摘要 + 偏好 + Top-3 教训，零 `handoff`/`skills` 泄漏），让同类缺陷在设计期即被规避。

---

## 实机演示

### 1. L0 极简顶栏与左右对称浮层（亮 / 暗双主题）

> **看点**：`①` 顶部低噪音工具栏收纳次级入口 · `②` 左侧实时舞台微胶囊与右侧项目 / Nyx 经验抽屉对称克制悬浮，中央对话流始终留白聚焦 · `③` 完整支持亮/暗主题平滑切换。

<p align="center">
  <img src="docs/assets/v0.6.0/l0-minimalist-workbench-light.png" width="100%" alt="Olympus4SWE v0.6.0 L0 极简顶栏与左右对称浮层工作台（亮色主题）" />
</p>

<p align="center">
  <img src="docs/assets/v0.6.0/l0-minimalist-workbench-dark.png" width="100%" alt="Olympus4SWE v0.6.0 暗色主题工作台与右侧项目上下文 / Nyx 记忆抽屉" />
</p>

### 2. Olympus Council B1 浮雕圆桌剧场与交叉挑刺

> **看点**：4 枚 256×256 古希腊铜版浮雕圆章围坐圆桌，实时呈现 FIFO 排队徽标、思考脉冲、弹簧气泡与 Round 2 广播/定向交叉挑刺弧线；点击即可一键跳转 L2 完整拓扑。

<p align="center">
  <img src="docs/assets/v0.6.0/olympus-council-b1-theater.png" width="100%" alt="Olympus4SWE v0.6.0 Olympus Council B1 古希腊浮雕圆桌讨论剧场与 Round 2 交叉挑刺" />
</p>

### 3. 旗舰产物 BlackNote v2 连续双轮交付实拍

> **看点**：在隔离环境中连续完成 Round 1（F1 多图上传、4/3/2 列不等高瀑布流与轮播放大灯箱）与 Round 2（F4 作者主页+关注双流、F7 分页/热榜/搜索历史与 500 篇性能压测），单测推进至 **`144/144 PASS`**，5 大核心接口 P95 全部 **`3.46–4.88 ms`**。

<p align="center">
  <img src="docs/assets/v0.6.0/blacknote-v060-flagship-masonry.png" width="100%" alt="Olympus4SWE v0.6.0 连续双轮交付旗舰产物 BlackNote v2：1440x900 4 列不等高瀑布流与极简黑白编辑部排版" />
</p>

---

## 独立验货护栏

> **工程铁律：干活的人绝不能自己给自己打满分，踩过的坑也不该靠模型凭运气记住。**

1. **冻结验收单（`GoalSpec`）**：开工前由人类拍板锁定需求范围与 SHA-256 哈希，开发 Agent 只读禁改。
2. **防偷改测试（`Test-Diff`）**：确定性审计每轮测试改动——允许按新规格合理更新旧测试，严禁静默删改或弱化断言。
3. **隔离冷启动验货（Argus）**：在 `os_bwrap` 沙盒内零共享上下文拉起真服务与浏览器验货，支持多项目并行复验。
4. **Nyx 跨轮教训闭环**：Argus 捕获并经返工转绿的真实缺陷由确定性代码自动沉淀为 `argus_red_to_green` 教训卡，下轮四体对齐自动受控注入并防噪声膨胀。
5. **L0 零点击清单与 2 轮止损**：交付卡首屏直接逐条打勾；连续两轮红牌自动停止空转，交由人类三选项裁决。

---

## `v0.6.0` 真机实测成绩

在完全隔离环境锁定 `pi / gemini-helium (high)` + Argus `os_bwrap` 零降档真机完成 BlackNote v2 连续双轮实战验收：

| 检验维度 | 实测结果 | 核心事实 |
| :--- | :---: | :--- |
| **Nyx 跨轮自动注入** | **`418 → 1,208` 字符** | Round 1 交付后自动沉淀项目摘要 + 2 张 `argus_red_to_green` 教训卡；Round 2 零提示自动召回 `nyx_lesson_ids: [2]`，零 `handoff`/`skills` 泄漏 |
| **跨轮避坑与一次过验** | **`13/13` 首轮全绿** | Round 1 Argus 捕 2 项响应式 CSS 阻塞缺陷经返工通过（`16/16`，`26m 36s`）；Round 2 逐字继承 `390px/768px/1024px` 护栏，**0 轮排版返工**（`17m 13s`） |
| **旗舰产物测试与性能** | **`144/144` · P95 `3.46–4.88 ms`** | 500 篇真实 PNG 封面 + 2,000 评论下 5 接口 P95 `< 5 ms`；20 并发 × 15 波 **`772.0 RPS`**、`0` 报错 |
| **双视口与冷重启 E2E** | **`0` 浏览器异常 · `CLS = 0`** | `1440×900` 与 `390×844` 全流程 + 进程冷重启持久化全部通过，`console.error = 0`、`pageerror = 0`、非预期 `>=400 = 0` |
| **主仓工程门禁** | **`119` 后端模块 · `113` 前端单测** | `ruff` 0 / `mypy` 0 / 架构不变量 `16/16` / `pnpm typecheck & build` 全绿 / OpenAPI `0.6.0` 零漂移 |

> 完整验收档案、Nyx 确定性采集与跨轮注入机制见 **[v0.6.0 发布归档](docs/releases/v0.6.0/README.md)**、**[CHANGELOG.md](CHANGELOG.md)** 与 **[docs/GUIDE.md](docs/GUIDE.md)**。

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
| **`v0.5.0`** | 已发布 | 单 Zeus 对话框多项目真并发、分片零锁存储、统一崩溃冷对账、多体讨论剧场与双态动态拓扑（[归档](docs/releases/v0.5.0/README.md)） |
| **`v0.6.0`** | **当前正式版** | Nyx 确定性交付采集与四体对齐 2K 受控注入闭环、Olympus Council B1 浮雕剧场、L0 极简顶栏与对称浮层克制（[归档](docs/releases/v0.6.0/README.md)） |

- [CHANGELOG.md](CHANGELOG.md) · [docs/releases/v0.6.0/](docs/releases/v0.6.0/README.md) · [docs/GUIDE.md](docs/GUIDE.md) · [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- [AGENTS.md](AGENTS.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [GLOSSARY.md](GLOSSARY.md) · MIT [LICENSE](LICENSE)

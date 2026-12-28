<p align="center">
  <img src="web/src/assets/favicon.svg" width="64" height="64" alt="Olympus4SWE logo" />
</p>

<h1 align="center">Olympus4SWE</h1>

<p align="center">
  <strong>保护人类注意力，凭独立验货交付。</strong><br />
  Flexible Execution, Deterministic Trust（执行自由，信任刚性）—— 驱动中立的软件工程控制面
</p>

<p align="center">
  <a href="#核心能力">核心能力</a> ·
  <a href="#物理隔离的独立验货体系">独立验货体系</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#工程实证与路线图">实证与路线图</a> ·
  <a href="docs/ARCHITECTURE.md">架构文档</a> ·
  <a href="docs/GUIDE.md">技术手册</a>
</p>

<p align="center">
  <img src="docs/assets/v0.3.0/zeus-workbench.png" width="100%" alt="Olympus4SWE Zeus 跨项目主交互屏与 Nyx 上下文侧栏" />
</p>

Olympus4SWE **不是又一个写代码的 Coding Agent，也不是把强模型绑死在固定轨道上的状态机框架**。它直接托管你本机现有的外部 Coding Agent（`pi`、`codex`、`opencode`、`codebuddy`、`claude_code`、`antigravity`、`zcode`），通过**物理权限隔离的独立真跑验货**与**纯本地 Markdown 资产底座**建立可审计的工程信任——让你 90% 的时间保持安静，只在关键分歧点做清晰选择题，需要查底细时随时一点击穿到全量现场。

---

## 核心能力

- **纯外部驱动，零自研 Coding Agent**：直接驱动你本机已装好的 Agent CLI（无内置 `NativeDriver` / `AgentLoop`，无可用驱动时 fail-closed 报错），支持跨角色异构混搭（如用高性价比模型写代码、换独立模型冷启动盲审）。
- **执行自由，信任刚性（Rail → Fence）**：主力由 Hermes 读取项目 Markdown Skill，在隔离 `git worktree` 中自由派活；原有 9 条确定性工作流降格为后台工具箱里给便宜小模型防跑偏的「省钱外骨骼」。
- **省心托管，保护注意力（Zeus + Hermes）**：`Zeus` 作为唯一跨项目主入口（拥本机完整执行权，仅对删库/强推等不可逆高危操作弹确认），承接自然语言沟通与对称选项卡裁决；`Hermes` 专职单项目拆活、重试与合并，**绝不下场改业务源码**。
- **渐进式白盒（L0 / L1 / L2）**：`L0` 首屏只露一句话结论、待拍板分歧与验货灯；`L1` 展开冻结验货单与带图证据包；`L2` 平时隐藏，10% 查底细时一点击穿到 **Ariadne 驾驶舱**（多波次并行 DAG、DiffGate 与原始日志）。
- **越用越懂项目的本地资产（Nyx）**：个人偏好、项目启动卡、踩坑教训（`lessons/`）与隐藏保底考卷全部以纯 Markdown 落在本地 `$OLYMPUS_HOME`，零云端强绑，支持三路混合召回与离线 `Nyx Dream` 复盘。

---

## 物理隔离的独立验货体系

> **工程铁律：干活的人绝不能自己给自己打满分。**

模型写代码越快，人工越不可能逐行审查全部 Diff。Olympus4SWE 用确定性 Python 控制面把**写代码、改考卷、验货**三类权限物理隔开，构成四实体闭环：

1. **冻结验货单（`Acceptance Spec`）**：开工前经四体评审与人类拍板锁定 SHA-256 哈希，明确 `out_of_scope` 边界，写代码 Agent **只读禁改**。
2. **仓外老功能保底集（`Holdout Vault`）**：存放在 `$OLYMPUS_HOME` 仓库外部并带 SHA-256 防篡改清单，写代码 Agent **既看不见也改不了**，防“改新坏旧”与背考卷作弊。
3. **独立冷启动真跑验货员（`Argus / Momus`）**：零共享对话历史，按项目启动卡真实运行命令、接口与 Playwright 浏览器；沙盒连不上的外部依赖必须诚实标黄 **`unverified_only`** 交人定夺，严堵假绿灯。
4. **带图验货证据包 + 2 轮硬止损（`Verification Receipt`）**：绝不接受口头“已测试通过”，结论直连实机截图与脱敏日志；重型返工**硬卡 2 轮止损**，消不掉红牌立刻停机带证据上报，防止死循环烧钱。

<p align="center">
  <img src="docs/assets/v0.3.0/architecture-pillars.png" width="100%" alt="Olympus4SWE 架构全景与物理权限隔离边界" />
</p>

<details>
<summary><strong>点击展开更多实机界面：L1 冻结验货单 · L1 防假绿灯实机验货 · L2 Ariadne 并行 DAG 驾驶舱</strong></summary>

<br />

| L1 开工前：Editorial `GoalSpec` 冻结验货单 | L1 交货时：实机验货与诚实 `未验证` 拦截假绿灯 |
| :---: | :---: |
| ![Editorial GoalSpec 冻结验货单](docs/assets/v0.3.0/goalspec-editorial.png) | ![Product E2E 实机验货与未验证诚实拦截](docs/assets/v0.3.0/verification-evidence.png) |

![L2 10% 按需深潜：Ariadne 多波次并行 Task DAG 驾驶舱](docs/assets/v0.3.0/ariadne-cockpit.png)

</details>

---

## 快速开始

需要 **Python 3.13+**、[`uv`](https://docs.astral.sh/uv/)、**Git**，以及至少一个本机已安装的外部 Coding Agent CLI（如 `pi`、`codex`、`claude_code`、`opencode`、`codebuddy`、`antigravity`、`zcode`；无需单独安装 Node 即可运行内置 Web 控制台）。

```bash
git clone https://github.com/kyrie21z/Olympus4SWE.git
cd Olympus4SWE
uv sync --locked
uv run olympus serve
```

浏览器打开 **`http://127.0.0.1:8765`** 即可使用 **Zeus 工作台**与 **Ariadne 深潜视图**。常用 CLI 入口：

```bash
uv run olympus zeus ask "给订单服务增加满 100 减 20 优惠券核销与并发防重用"
uv run olympus verify status --project my-app     # 查看仓外 Holdout 保底集与校验状态
uv run olympus memory search "退款分摊"           # 检索 Nyx 本地 Markdown 教训与项目启动卡
```

> 外部驱动混搭、无头会话（`olympus session`）、可选 LLM Gateway 与分阶段 CLI 详见 **[docs/GUIDE.md](docs/GUIDE.md)**。

---

## 工程实证与路线图

### 仓内可溯源实测基线
- **端到端对照（`BlackNote Dev`，同基于 `qwen3.8-flash`）**：单兵 `Pure Pi 1.5.2` 5 分钟快速产出 1,450 行单体原型（约 ¥0.23）；`Olympus4SWE v0.1.0` 承接更重的 5 能力规格，4 波次 7 切片并行交付 33 文件 / 6,804 行工程，0-token 逃生舱拦截自愈 1 次裸 `# noqa`，达成 **`27/27` 交付验收 + `9/9` Playwright 重启 E2E 全绿**（约 ¥4.65）——详见 [实拍对照页](docs/releases/v0.1.0/blacknote-pure-pi-vs-o4e.html) 与 [完整对比说明](docs/GUIDE.md#工程验证与实测对照)。
- **`v0.4.0` 四层实机 Go/No-Go 验收与物理减法（`snippet-vault` + `blacknote-v2`）**：默认路由收敛为 `Rail → Fence`（Markdown Skills + `benchmark_guard` 350 行物理原语），T3 零剧透 `markdown.js` 性能优化 `3` 轮全 `keep`（`7.405 ms → 5.122 ms`，**`-30.83%` / `~1.45×`**）；Zeus 对齐持久 CLI + MCP 后 6 轮 0 断流、Turn 4–6 缓存命中 **`92.6%–93.5%`**（uncached input **`-81.9%`**）；`pi` 与 `antigravity (ACP)` 双通道等价实跑通过；`Test-Diff` 门禁实现 T4a 过时测试 `9/9` 自动放行、T4b 偷松断言红牌拦停并 2 轮止损弹 Zeus 三选项裁决卡；`pkill -9` 冷对账清零僵尸态（`2 → 0`，`0` 假 `clarify`）；四层考卷全绿后净删旧验证栈 **`9,269` 行**——详见 [v0.4.0 演进对比](docs/releases/v0.4.0/v03-to-v04-evolution.html)。
- **`v0.3.0` 全链路纯视觉黑盒实测（`blacknote-v2`）**：Hermes 迁移原生外部 CLI 持久会话 + MCP 后二轮输入 Token 由 `14,974` 降至 `2,324`（`-84.5%`）；Argus `os_bwrap` 独立验货 **`11/11 PASS`**（`27` 张实机截图 + `6` 份脱敏日志，零 `console`/4xx-5xx 错误）；交付物重启持久化 E2E **`7/7 PASS`**；5 套工作流矩阵 **`5/5 PASS`**（含 `pstack_hillclimb` `1.72x` 沙盒 / `1.63x` 宿主提速）；零剧透自然语言检索优化达 **`2.19x` 中文 / `1.73x` 英文**提速——详见 [v0.3.0 演进对比](docs/releases/v0.3.0/v02-to-v03-evolution.html)。
- **路由与决策评测**：Zeus Routing v2 54 例无剧透实测 Strict Top-1 **`93.6%`**、Deliberative Overkill **`0.0%`**（[报告](tests/evals/reports/zeus_routing_v2_live_v1/summary.md)）；多视角审议较常规蓝图 Tradeoff 权衡覆盖提升 **`+43.3%`**（[报告](tests/evals/reports/deliberative_blueprint_baseline_v1/summary.md)）。
- **机械质量门禁**：全仓 **`111` 个**单测 / 契约 / 架构不变量 / Playwright 浏览器测试文件，CI 机械强制 **7 条架构红线**（[test_architecture_invariants.py](tests/unit/test_architecture_invariants.py)）。

### 版本演进路线（`v0.1.0` → `v0.5.0`）

| 版本 | 状态 | 核心交付 |
| :--- | :---: | :--- |
| **`v0.1.0`** | 已发布 (`2026-11-25`) | 确定性 SDLC 控制面底座、声明式 Workflow 引擎、Meta-Harness 外部驱动隔离与 Ariadne 观测台（[归档](docs/releases/v0.1.0/README.md)）。 |
| **`v0.2.0`** | 已发布 (`2026-12-27`) | 完整多层架构立起来：Zeus + Hermes + Nyx 本地资产 + 独立验证四实体骨架 + 双层前端工作台（[归档](docs/releases/v0.2.0/README.md)）。 |
| **`v0.3.0`** | 已发布 (`2026-12-27`) | 端到端真机实证与原生 CLI 控制面：Hermes 持久 CLI+MCP、Trust-2 裁决交棒与 L0/L1 证据抽屉、Stage 1 意图护栏、Argus `os_bwrap` 独立验货 `11/11` 与 5 套工作流矩阵全通（[归档](docs/releases/v0.3.0/README.md)）。 |
| **`v0.4.0`** | **已发布 (`2026-12-28`)** | **`Rail → Fence`、统一 CLI+MCP 控制面与可见信任**：`benchmark_guard` 物理原语与单账本四体讨论、Zeus 持久 CLI+MCP 与 `antigravity (ACP)` 双通道一等公民、L0 零点击逐条清单 + 2 轮止损三选项裁决卡 + `Test-Diff` 防偷改审计、L2 动态四神事件图与 In-Flight 首屏可观测性、启动冷对账及净删 **`9,269` 行**旧验证栈（[归档](docs/releases/v0.4.0/README.md)）。 |
| **`v0.4.1`** | 下一阶段演进 | **双态动态进度拓扑**：在 L2 动态执行图中融合实线 MCP 事实事件与 `update_plan` 虚线活计划，实现预期路径与真实轨迹的实时对照。 |
| **`v0.5.0`** | 远期里程碑 | **单对话框多项目真并发开发**：在单一 Zeus 对话入口下并行协调多仓库、多 Hermes 编排与跨项目依赖交付。 |

---

## 文档与开发

- [产品架构与设计主文档（`docs/ARCHITECTURE.md`）](docs/ARCHITECTURE.md) · [本地交互式全景图（`docs/architecture-v2.html`）](docs/architecture-v2.html)
- [深度技术手册（产品定位对比 · CLI 速查 · 7 条 CI 不变量 · 仓库结构）](docs/GUIDE.md)
- [版本历史（`CHANGELOG.md`）](CHANGELOG.md) · [v0.4.0 可视化归档](docs/releases/v0.4.0/README.md) · [v0.3.0 可视化归档](docs/releases/v0.3.0/README.md) · [v0.2.0 可视化归档](docs/releases/v0.2.0/README.md) · [v0.1.0 可视化归档](docs/releases/v0.1.0/README.md) · [BlackNote 纵向基准](benchmarks/blacknote/HISTORY.md)
- [仓库工程契约（`AGENTS.md`）](AGENTS.md) · [贡献指南（`CONTRIBUTING.md`）](CONTRIBUTING.md) · [领域术语表（`GLOSSARY.md`）](GLOSSARY.md)

MIT License — 详见 [LICENSE](LICENSE)。

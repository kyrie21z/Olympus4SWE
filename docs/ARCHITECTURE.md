# Olympus4SWE 产品架构与技术设计（`v0.6.0`）

- **状态**：`v0.6.0` 主线定型（六大规范实体 + `Fence` 确定性围栏体系 + 双层工作台 + 本地上下文系统 `Nyx` 全链路闭环）
- **版本演进脉络**：
  - **`v0.1.0`**（已发布）：底层执行底座与确定性 Workflow 引擎立起来；
  - **`v0.2.0`**（已归档）：多层架构骨架落地（`Zeus` + `Hermes` + `Nyx` 本地资产 + 独立验证四实体 + 双层前端骨架）；
  - **`v0.3.0`**（已归档）：端到端真机跑通与 Trust 证据闭环（堵死假绿灯、修通裁决交棒与连续信任流、`blacknote-v2` 端到端实跑过关）；
  - **`v0.4.0`**（已落地）：**执行护栏全面收敛为 Fence（围栏/护栏）**——执行过程全面松绑为 Tool-First 按需调用，只守住物理硬围栏（`git worktree` + `write_scope` + `DiffGate`、仓外隐藏保底考卷、冷启动真跑验货与证据包），并集成视觉驱动的模拟点击验货与四席议事席（`Olympus Council`）；
  - **`v0.5.0–v0.6.0`**（当前主线）：多项目并发控制面收敛、交付后自动捕获进入 `Nyx` 上下文系统，并正式统一 **六大规范实体**（`Zeus`、`Olympus Council`、`Hermes`、`Hephaestus`、`Argus`、`Nyx`）与 **Olympus L0–L2 双层工作台** 口径。
- **全景可视化架构图**：[docs/architecture-v2.html](architecture-v2.html)（自包含单页 HTML，无外部 CDN 依赖，支持亮/暗色自动适配，可在本地浏览器直接打开查看）；GitHub 首页静态高清版见 [docs/assets/v0.3.0/architecture-pillars.png](assets/v0.3.0/architecture-pillars.png)。

> 本文档在保留 Olympus4SWE 第一性原理技术根基的前提下，定义 `v0.6.0` 主线产品与技术架构：以「模型吞 Workflow」后的长期不可替代价值为核心，确立六大规范实体、确定性 **Fence（围栏/护栏）** 与权限物理隔离的独立验证体系。历史决策脉络请参阅 [docs/adr/](adr/) 与 [docs/releases/](releases/)。

---

## 1. 产品定位重塑与第一性原理根基

### 1.1 我们正在面对的时代变化：“模型吞 Workflow”

随着大语言模型持续进化，一个清晰的工程趋势是**强模型正在吞掉写代码的固定工作流**：

- **对便宜小模型（如 Flash 级）**：严丝合缝的 9 条确定性工作流就像“标准作业手册”，能显著防漏测、防跑偏，性价比极高；
- **对强模型（如 Claude / GPT / Neon）**：硬按着它走死板的多步流程反而绑手脚、切碎上下文、既慢又贵；
- **对真实用户的长尾场景**：面对特定项目的专属流程，如果每加一条工作流都要写 YAML、改引擎、找 Benchmark 调优，扩展阻力太大。

因此，**9 条确定性工作流不再作为产品主打卖点**，而是降级为后台工具箱里的 **“Skill 升级版 / 小模型省钱外骨骼”**。

### 1.2 真正不会被模型吞掉的三根产品支柱

不管模型再强、写代码再快，有三件事永远需要独立于模型之外的工程系统来兜底，这也是 **Olympus4SWE 的真正核心价值**：

1. **省心托管，保护注意力（Zeus + Olympus Council + Hermes）**：用户平时只跟 `Zeus` 一人对话、只做关键选择题，复杂需求经四席议事席（`Olympus Council`）收敛共识，底层拆活、调度、重试与合并由 `Hermes` 在后台静默消化。
2. **独立验货，让客户放心用（Argus 独立验证体系）**：模型越强、产出越快，人工越看不完代码；“干活的人绝不能自己给自己打满分”这条铁律反而越值钱。用确定性 **Fence（围栏/护栏）** 把“写代码（`Hephaestus`）、改考卷、验货（`Argus`）”权限物理分开，凭真跑截图与日志交货。
3. **越用越懂项目的本地上下文系统（Nyx）**：个人偏好、项目启动方式、踩过的坑、以及越攒越厚的“老功能保底考卷”全部纯本地沉淀，不随对话结束或切换模型而归零。

### 1.3 第一性原理：4 个不可简化的工程痛点与承重原则

v2 架构仍然扎根于 Olympus4SWE 的第一性原理，直面 Agent 软件工程中 4 个本质问题：

1. **意图有歧义 → 做错方向**：未取证与澄清即按隐含猜测写代码，必须通过开工摸底与冻结契约拦截。
2. **复杂任务长程失焦 & 并发互相踩踏**：通过独立 `git worktree` 沙盒、不相交 `write_scope` 与后置 `Diff Gate` 物理隔离并发写入，只读调研与审查按需冷启动卸载。
3. **自写自审确认偏误**：同一上下文中的编码 Agent 天然偏向自证清白，必须由确定性门禁 + 仓外隐藏保底集 + 冷启动独立验货员提供真实运行证据。
4. **过程黑盒、失控难干预**：所有状态迁移、工具里程碑、Diff、实测证据与人工裁决统一写入只追加 SQLite WAL 事件流，既支持 L1 极简交互，也支持 L2 无损深潜与运行中 `steer` / 暂停 / 恢复。

承重设计原则一以贯之：

- **确定性控制面 vs. 概率模型面**：状态迁移、DAG/写域校验、`Diff Gate`、单调预算账本、并发/深度上限与哈希绑定审批全部由确定性 Python 代码掌控；LLM 仅负责提出规格、编排方案、代码、测试与审查意见。
- **简单可组合原语，拒绝重型黑盒框架**：原生 Python 状态机 + SQLite 持久化，不引入重型第三方编排黑盒。
- **外部驱动执行（零自研 Coding Agent）**：生产代码严禁内置或回退自研 Coding Agent；所有编码与仓库操作均通过外部 `AgentDriver`（`pi`、`opencode`、`codebuddy`、`codex` 或注册外部驱动）在隔离沙盒内执行。

---

## 2. 六大规范实体与四层全景架构

`v0.6.0` 主线由职责清晰、互不越权的 **六大规范实体**（`Zeus`、`Olympus Council`、`Hermes`、`Hephaestus`、`Argus`、`Nyx`）与确定性 **Fence（围栏/护栏）** 组成（直观全景图见 [docs/architecture-v2.html](architecture-v2.html)）：

| 规范实体 | 核心定位与权责边界 | 取代的早期命名 |
| :--- | :--- | :--- |
| **Zeus** | 主控、需求收口与最终裁决（L0 单一对话入口与红黄绿灯人工裁决、跨项目编排与高危确认） | — |
| **Olympus Council** | 四席议事席（`Captain` / `Researcher` / `Logician` / `Critic`）多题共识讨论，收敛需求歧义与架构边界 | 取代旧版 `Prometheus` / `Athena` |
| **Hermes** | 单项目总管编排、DAG 任务调度与并发协调（读 Markdown Skill / 可选工作流插件、派发与合并、上报红线） | 取代旧版 `Chronos` / `Athena` 调度职责 |
| **Hephaestus** | 严格在 `git worktree` + `write_scope` + `DiffGate` **Fence（围栏）** 内施工的外部 Coding Harness 执行工人 | — |
| **Argus** | 零先入偏见的冷启动独立验货与多维审查官，基于真实运行面与冻结契约出具验货证据包 | 取代旧版 `Momus` |
| **Nyx** | 跨轮演进的本地**上下文系统**（Context Subsystem），纯本地 Markdown 真值 + 可丢弃检索 + 离线 `Nyx Dream` 巩固 | 统一称「上下文系统」，非「记忆系统」 |

```text
┌────────────────────────────────────────────────────────────────────────────┐
│  L0 · 极简双层前端（Olympus Web Workbench · 保护用户注意力）               │
│  ├─ L0/L1 主交互屏（90%）：Zeus 连续对话流 + Nyx 抽屉 + 3 类高价值卡片     │
│  └─ Olympus L2 执行详情（10%）：拓扑图 / Task DAG / 瀑布 / Diff 与日志     │
├────────────────────────────────────────────────────────────────────────────┤
│  L1 · 主控与议事层：Zeus（单一入口与最终裁决） + Olympus Council（四席）   │
│  └─ 日常对话、需求收口、四席共识讨论、跨项目汇总、红黄绿灯对称人工裁决     │
├────────────────────────────────────────────────────────────────────────────┤
│  L2 · 编排与围栏施工层：Hermes（总管调度） + Hephaestus（外部 Driver 工人）│
│  ├─ 主力模式：读 Markdown Skill 自由编排 → git worktree + write_scope 围栏 │
│  └─ 降本插件：按需调用 9 条确定性工作流（Skill 升级版 / 小模型省钱外骨骼） │
├────────────────────────────────────────────────────────────────────────────┤
│  L3 · 独立验证体系：Argus（冷启动独立验货与多维审查 · 权限物理隔离）       │
│  ├─ 1. 验货单 (Acceptance Spec)        2. 仓外老功能保底集 (Holdout Suite) │
│  └─ 3. 独立验货官 Argus (Verifier)     4. 验货证据包 (Verification Receipt)│
├────────────────────────────────────────────────────────────────────────────┤
│  L4 · 本地上下文系统：Nyx（Context Subsystem · $OLYMPUS_HOME）             │
│  └─ 个人档案 · 项目说明书/启动卡/教训 · 仓外隐藏保底集 · Nyx Dream 离线复盘│
└────────────────────────────────────────────────────────────────────────────┘
```

### 2.1 L0 · 极简双层前端（Olympus Web Workbench）

- **L0/L1 主交互屏（90% 时间停在这里）**：
  - 类似聊天工具的极简界面：左侧管理项目与会话，中间是 **Zeus 连续对话流**，右侧按需抽拉 **Nyx 上下文便签与项目状态**。
  - 只有 **3 类高价值卡片** 会浮到用户眼前，绝不拿底层噪音刷屏：
    1. **澄清选项框**：需求有歧义时一键点选，减少手打与语音误差（对应 `#384`）；
    2. **强上报裁决卡**：遇方向取舍、高风险改动或返工止损时弹出“现状 + 对称选项 + 利弊”（对应 `#353`）；
    3. **验货证据单**：交付时给出逐条实测结果、真机截图、老功能通过数及诚实标黄的“未验证”项。
- **Olympus L2 执行详情（10% 查底细时点进去）**：
  - 完整保留重型观测视图——**拓扑图、任务拆解 DAG、事件浏览器、耗时瀑布、完整 Diff 与测试日志**（底层内部服务标识保留 `Ariadne`，对外统一称 **Olympus L2 执行详情**）。平时完全隐藏不抢注意力，需要排查“派了几个 `Hephaestus` 工人、哪步花了钱/报错”时点击任务一钻到底。

### 2.2 L1 · 主控与四席议事层：Zeus + Olympus Council

- **Zeus 做什么**：
  - 承接用户所有日常自然语言沟通、需求收口、新建项目并自动交棒、跨项目状态汇总；
  - 拥有本机完整执行权（通过守护机制仅对删库、强推等不可逆高危动作弹窗确认），避免简单本机操作被机械阻断；
  - 接收各项目 `Hermes` 的强上报事件，整理成无偏见的对称选项卡（红/黄/绿灯裁决关口）请用户拍板，并通过 Trust-2 连续信任流承接裁决后进展；
  - 管理用户跨项目偏好、`Nyx` 上下文召回与裁决推翻记录。
- **Olympus Council（四席议事席）做什么**：
  - 在需求存在多维歧义或架构权衡时，由 **Captain / Researcher / Logician / Critic** 四席并发取证与受控交锋，把开放问题收敛为结构化澄清项与冻结契约，避免未经对齐直接编码。
- **绝不做什么（硬不变量）**：
  - `Zeus` 不绕过 `Hermes` 直接微操底层 `Hephaestus` 编码工人，也不替用户跳过高危动作的显式确认。

### 2.3 L2 · 编排与施工层：Hermes + Hephaestus（确定性 Fence 围栏内施工）

不再把 9 条工作流摆在最高位、也不再另造“第 10 条总管工作流”跟 `Hermes` 职责撞车；**`Hermes` 本身就是单个项目的唯一 Orchestrator**，所有业务代码改动均由其派发外部 **Hephaestus** 编码工人在确定性 **Fence（围栏/护栏）** 内执行。

- **Hermes 只做 5 件事**：
  1. **开工摸底与定验货单**：快速查看项目现状与 `Nyx` 历史规矩；若有歧义或暗坑，先通过 `Olympus Council` / 防坑清单与用户对齐“做到啥样算完”。
  2. **看菜下碟，按需选两种干活方式**：
     - **默认主力 · 自由编排（强模型 / 长尾活 / 项目专属流程）**：直接读取项目里的普通大白话操作手册（Skill / Markdown），自己拆解 DAG 步骤，在独立隔离目录（`git worktree`）与 `write_scope` + `DiffGate` **Fence** 内派生外部 Coding Harness 工人 **Hephaestus**（`pi` / `opencode` / `codebuddy` / `codex` 等，**严格守住零自研 Coding Agent 不变量**）并行或串行干活；
     - **降本插件 · 确定性工作流（Skill 升级版）**：将原有 9 条工作流降格为后台工具，仅在配便宜小模型托底省钱或执行高频稳产任务时按需调用。
     - *自然演进路径*：`大白话 Skill（随时写、零阻力） → Hermes 自由照着跑 → 跑熟且想用小模型省钱时，再固化成确定性工作流`。
  3. **盯进度、兜底小故障、合成果**：处理 `Hephaestus` 中途报错/超时，由确定性代码卡死预算、并发数、递归深度与改动范围，多路干完后安全合并。
  4. **组织独立验货**：不轻信写代码工人的自检，强制交给冷启动独立验货官 **Argus** 真跑挑刺，红牌打回返工（重型验收硬卡 **2 轮止损**）。
  5. **小事自扛，大事必报，干完留账**：触发红线立刻停机上报 `Zeus`；验收全绿后提交证据回执并沉淀经验进 `Nyx`。
- **Hermes 绝不做什么**：
  - 自己不下场改业务源码（防既当运动员又当裁判、防上下文被细节撑爆）；
  - 不替用户拍板商业方向、高风险删除或核心架构变更；
  - 不跨项目越界管别的项目。

### 2.4 L3 · 独立验证体系：Argus（防客户投诉的核心防线）

验证体系的本质是**用确定性 Fence 把“写代码权限（`Hephaestus`）、改考卷权限、验货权限（`Argus`）”物理隔开**，由 **4 个核心实体** 构成（以“给在线商城加满 100 减 20 优惠券”为标准心智模型）：

| 实体 | 定位与权限边界 | 具体做什么（优惠券例子） | 拦住哪类客诉 |
| :--- | :--- | :--- | :--- |
| **1. 验货单** (`Acceptance Spec`) | 开工前冻结；**写代码 AI 只读禁改** | 借助内置“飞行员防坑清单库”（钱/并发、权限、表单空值、老数据升级），Hermes 自动挑 3–5 条最相关暗坑弹选项框，用户 10 秒勾选冻结（如：连点防重用、部分退款按比例退）。 | 拦住“需求做偏”与新手漏掉的隐性暗坑 |
| **2. 仓外老功能保底集** (`Holdout Regression Suite`) | 存 `$OLYMPUS_HOME` 仓外；**写代码 AI 既改不了、也偷看不见** | 独立存放的自动化核心场景集（登录、普通下单、支付等）。每次新功能验完，挑 1–2 条最核心场景沉淀进去越攒越厚；业务真改旧规则时，需人工点“批准更新旧题”解锁。 | 拦住“加新功能改坏昨天好用的老功能”与 AI 改考卷/背答案作弊 |
| **3. 独立验货官 Argus** (`Independent Verifier`) | **全新大脑**，零先入偏见，不共享 `Hephaestus` 写代码对话历史（支持换模型盲审） | 读取项目“启动卡”（怎么起服务/建假数据/哪些外部接口连不上），按类型真跑程序并做多维审查：网页用真实浏览器点并截图、接口真发并发/脏数据请求、CLI 核对真产物，顺手查安全与兼容红线。 | 拦住“自写自测假绿灯”与“Happy Path 幻觉” |
| **4. 验货证据包** (`Verification Receipt`) | 交付硬凭证；**禁止嘴上说“测过了”** | 逐条列出通过/失败及真实截图日志；沙盒真连不上的外部环境（如真微信扣款）必须**诚实标黄“未验证”**交人定夺。发现问题分**红牌（必改）**与**黄牌（建议不卡交货）**，带复现步骤打回。 | 拦住“隐瞒盲区”与交付黑盒 |

- **吸收自业界实战的关键护栏**：
  - **极速左移 + 2 轮硬止损（Stripe Minions 经验）**：格式/类型/定向单测压在本地秒级拦截；重型独立验货返工**硬性封顶 2 轮**，2 轮仍消不掉红牌立刻停机带证据上报人，拒绝无效烧钱空转。
  - **仓外隐藏考卷（StrongDM Holdout 经验）**：核心保底集放在仓库外，防止写代码 Agent 看见用例后硬凑过拟合。
  - **报错自带修复指引（OpenAI Harness 经验）**：自动架构/边界检查报错直接写明“如何改对”，喂回小弟一轮修完。
  - **按风险分级开关（防把小改动拖慢）**：改文案/样式走轻量档（秒级快检 + 实测截图）；动钱/数据/权限/核心流程走全量档（四实体全开）。

### 2.5 L4 · 本地上下文系统：Nyx（Context Subsystem · `$OLYMPUS_HOME`）

纯本地文件系统（Markdown 真值 + 可丢弃混合检索索引，零云端/数据库强绑），沉淀四类越用越值钱的资产：

1. **个人偏好档案**（`profile.md`）；
2. **项目说明书、启动卡与踩坑教训**（`projects/<slug>.md` + `lessons/`）；
3. **仓外隐藏老功能保底集 & 飞行员防坑清单库**；
4. **离线夜间复盘（Nyx Dream）**：从人工改判、上报记录与验货打回中自动提炼长期规则（二期可扩展为 Hermes 闲时代码大扫除）。

---

## 3. CI 机械守护的架构不变量

下列边界由 [`tests/unit/test_architecture_invariants.py`](../tests/unit/test_architecture_invariants.py) 与 [`.github/workflows/ci.yml`](../.github/workflows/ci.yml) 在 CI 中自动强制检查（详见 [AGENTS.md](../AGENTS.md)）：

1. **确定性控制面 vs. 概率模型面**：状态迁移、DAG 校验、`write_scope` / `DiffGate`、单调预算账本、哈希绑定审批归确定性代码独占。
2. **纯净底座（`core/`）**：`src/olympus/core/` 禁止导入同级 `olympus.*` 包、厂商 LLM SDK、Web/CLI 框架或 `tests`。
3. **厂商 SDK 隔离**：仅 `src/olympus/providers/` 允许导入 `openai` 或 `anthropic`。
4. **表现层解耦**：核心与运行时层（`core/`、`providers/`、`tools/`、`harness/`、`stages/`、`graph/`、`memory/`、`session/`）禁止导入 `olympus.web`、`olympus.cli`、`fastapi`、`uvicorn` 或 `typer`。
5. **评测独立性**：严格单向依赖（`tests/evals/ → src/olympus/`），生产代码严禁导入 `tests`。
6. **前端契约纪律**：`web/src/` 下禁止无类型 `.js`/`.jsx` 文件；后端 OpenAPI 契约变动必须同步 `web/src/api/schema.d.ts` 与 `src/olympus/web/static/`。
7. **纯外部驱动执行（零自研 Coding Agent）**：生产代码严禁实现或回退内置 Coding Agent（`NativeDriver` / `AgentLoop`）；`auto` 在无可用外部驱动时 fail-closed 抛出 `ExternalDriverUnavailableError`。

---

## 4. 代码库真实模块化映射

```text
Olympus4SWE/
├── AGENTS.md                        # 仓库技术导航与 CI 不变量契约
├── GLOSSARY.md                      # 核心领域术语表
├── pyproject.toml                   # uv + Python 3.13
├── docs/
│   ├── ARCHITECTURE.md              # 本文档（v0.6.0 主线架构与技术设计）
│   ├── architecture-v2.html         # 自包含交互式全景架构图（亮/暗色适配）
│   ├── adr/                         # 架构决策记录（ADR-0001 .. ADR-0004）
│   └── releases/                    # 版本归档可视化（v0.1.0 .. v0.6.0）
├── src/olympus/
│   ├── core/                        # 强类型契约、SHA-256 指纹、DAG/Scope 校验、SQLite 事件与状态存储
│   ├── providers/                   # 可插拔 LLM 注册表、粘性故障转移池、官方 SDK 薄适配层
│   ├── tools/                       # 防呆 ACI 原语（绝对路径约束、有界输出与可操作报错）
│   ├── harness/                     # 外部 AgentDriver（Hephaestus：pi/opencode/codebuddy/codex）、DiffGate Fence、逃生舱预门禁、worktree 沙盒、TurnReceipt
│   ├── stages/                      # 需求对齐（align.py / Olympus Council）、架构设计（design.py）、编排执行（orchestrate.py）、Post-DAG Argus 独立验货与 verify_product
│   ├── graph/                       # 声明式 YAML 工作流引擎与 9 条结构化工作流 + direct_agent（降级为 Hermes 可选插件）
│   ├── memory/                      # Nyx 本地上下文系统（Vault、三路混合检索、Harvester、Nyx Dream 复盘）
│   ├── session/                     # Zeus 全局控制面、Hermes 单项目总管、无头暂停/恢复运行器、强上报与策略路由
│   ├── skills/                      # 渐进式披露 Skill 包
│   ├── web/                         # FastAPI 服务（内部服务标识保留 Ariadne）、OpenAPI 契约（openapi.json）、事件只读投影、SSE、Supervisor 与静态资源
│   └── cli/                         # Typer CLI 入口（olympus / zeus / hermes / memory / session）
├── web/                             # React 19 + TypeScript + Tailwind v4 双层前端（L0/L1 Zeus 主屏 + Olympus L2 执行详情）
├── benchmarks/                      # 纵向全生命周期评测记录（BlackNote Dev）
└── tests/
    ├── unit/                        # 内核不变量、DAG/写域、Nyx/Zeus/Hermes、设计系统与 Playwright E2E 测试
    └── evals/                       # 独立评测套件（ClarifyCodeBench / Ambig-SWE / SWE-Interact / Nyx / Escalation）
```

---

## 5. `v0.6.0` 架构能力盘点

| 架构层级 | `v0.6.0` 主线已落地能力 | 后续按需演进方向 |
| :--- | :--- | :--- |
| **L0 极简前端** | L0/L1 `Zeus` 单一对话主屏、`Olympus L2 执行详情`（底层内部服务标识 `Ariadne`）、`Nyx` 上下文抽屉、澄清选项框、强上报裁决卡、验货证据包展示与四席议事剧场 | 持续打磨极端窄屏与多项目并行视图体验 |
| **L1 Zeus + Olympus Council** | 零读仓控制面、四席议事席（`Captain / Researcher / Logician / Critic`）多题共识讨论、建项目交棒、`Hermes -> Zeus -> User` 红黄绿灯强上报裁决与 2 轮止损接管 | 扩展多项目优先级调度与跨项目依赖感知 |
| **L2 Hermes + Hephaestus** | `Hermes` 单项目总管编排 + 隔离 `git worktree` / `write_scope` / `DiffGate` **Fence** 围栏施工 + 外部 `AgentDriver`（`Hephaestus`）并发调度 + 9 条可选确定性工作流插件 | 持续丰富外部 Harness 生态与项目级 Markdown Skill 复用 |
| **L3 Argus 独立验证体系** | 冻结 `Acceptance Spec`、`$OLYMPUS_HOME` 仓外隐藏 `Holdout Regression Suite`、`Argus` 冷启动独立验货与多维审查（真实浏览器/API/CLI + 视觉 QA）与 2 轮硬止损 `Verification Receipt` | 按需引入核心逻辑变异测试抽检与第三方接口数字孪生 |
| **L4 Nyx 上下文系统** | 本地优先三层 Markdown 真值（`Nyx Vault`）、三路混合检索、交付后自动捕获、`Nyx Dream` 离线复盘与项目启动卡/保底考卷契约 | 扩展 `Hermes` 闲时架构巡检与持续去熵（Garbage Collection） |

---

## 6. 演进路线回顾与后续扩展（Phase A/B 已落地 → Phase C 按需演进）

### 已落地核心闭环（`v0.2.0` → `v0.6.0`）

1. **Hermes 总管化与 Fence 围栏施工**：暴露最小确定性编排原语（面向外部 `AgentDriver` 工人 `Hephaestus`，严守零自研 Coding Agent 红线），将 9 条确定性工作流收敛为可选降本插件，并以 `git worktree` + `write_scope` + `DiffGate` + 预算/并发/深度上限构成确定性 **Fence**。
2. **Olympus Council 四席议事与 Zeus 裁决收口**：通过 `Captain / Researcher / Logician / Critic` 四席受控交锋收敛需求歧义，配合 `Zeus` 红黄绿灯对称裁决卡保护用户注意力。
3. **Argus 独立验证体系与 Nyx 上下文闭环**：落地 `$OLYMPUS_HOME` 仓外隐藏保底考卷、开工防坑勾选、冷启动真跑验货官 `Argus`、2 轮硬止损与交付后自动写入 `Nyx` 上下文系统。

### Phase C · 后续按需演进方向

1. **核心逻辑变异测试抽检**（参考 Stryker / Chaos-MCP）：针对高风险算账/权限改动注入少量小故障，专门抓 AI 写的“假绿灯水货测试”；
2. **Hermes 闲时代码大扫除**（参考 OpenAI Garbage Collection）：依托 Nyx 夜间节奏定期巡检死代码、重复粘贴与架构腐烂，自动提轻量重构 PR；
3. **外部接口故障模拟替身**（参考 StrongDM / Drizz Digital Twin）：按需为关键第三方接口配置会故意超时、限流、报 500 的本地替身，专测断网与重试兜底；
4. **发布与回滚检查表**：为上线交付补齐数据迁移兼容性、灰度与一键回滚核对项。

---

## 7. 外部标杆参考与历史 ADR

- **Anthropic**：长程应用三角色（Planner / Generator / Independent Evaluator + Playwright 真跑）Harness 设计
- **Stripe Minions**：确定性节点与 Agent 节点交错的 Blueprints、本地秒级快检与重型 CI 2 轮硬上限
- **OpenAI Harness Engineering**：报错自带修复指引的自定义 Linter 与定时清理架构熵增的 Garbage Collection
- **StrongDM Software Factory**：仓外隐藏验收场景（Holdout Scenarios）与第三方服务数字孪生
- **Martin Fowler & Thoughtworks**：AI 时代的“Middle Loop（人退居监督与验货位）”与回归测试安全网
- **GitHub 开源生态**：变异测试（Stryker / Chaos-MCP）与 API 仿真替身（Drizz GitHub Twin）
- **仓内历史 ADR**：
  - [ADR-0001：Ariadne Graph Island (React Flow + ELK)](adr/0001-ariadne-graph-island-reactflow-elk.md)
  - [ADR-0002：Meta-Harness `AgentDriver` 接缝与后置 `Diff Gate`](adr/0002-meta-harness-driver-and-watchdog.md)
  - [ADR-0003：务实自研/选型边界（FastAPI + OpenAPI、React/TS SPA 与官方 SDK）](adr/0003-pragmatic-foundation-fastapi-react-sdks.md)
  - [ADR-0004：原生多工作流与 pstack 原语](adr/0004-native-multi-workflow-and-pstack-primitives.md)（v2 中其 9 条确定性工作流收敛为 Hermes 的可选降本插件）

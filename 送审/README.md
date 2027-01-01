# Olympus4SWE 课程预答辩与最终送审材料总索引（B3 组）

本目录归档 **Olympus4SWE（`v1.0.0`，六实体架构：Zeus / Olympus Council / Hermes / Hephaestus / Argus / Nyx）** 对应《软件工程与项目实践》课程预答辩与最终送审的全部交付材料。全部内容严格对照课程原件 **《软件工程与项目实践》送审和提交准备-B.docx** 逐项核验，并与仓库根目录 [README.md](../README.md#送审) 的 `## 送审` 章节一一对应。

- **平台工程公开仓（`TWGIT URL1 (WF4SE)`）**：`https://github.com/kyrie21z/Olympus4SWE`（`v1.0.0` 合入 PR `#759` 隔离 PR 分支交付 + `watch_pr_ci`，以及 PR `#761` Nyx × KyMem 三通道混合召回与 Pre-Turn 确定性注入，24-query 评测 `R@1` 达 `100.0%`、Argus 盲审严格 `0%` 注入）
- **旗舰案例项目公开仓（`TW GIT URL2 (SE PRJ)`）**：`https://github.com/kyrie21z/blacknote`（**BlackNote** — Node.js 24 零依赖全栈极简黑白 CS/AI 技术笔记社区，累计 6 个 CI 全绿 PR、含真实并发 PR 冲突探测与自动解冲突返修、`288/288` 自动化测试全绿、落地 F16 禅模式与 F14 版本历史行级 Diff 回滚；与平台仓物理分离，绝不打入平台 `code.zip`）

---

## 1. 送审材料目录清单

| 序号 | 材料路径 | 用途说明 | 当前状态 |
| :--- | :--- | :--- | :--- |
| 1 | [README.md](./README.md) | 送审总索引、Word 标红硬要求逐项核对清单与群文件提交打包指引 | **已对齐 `v1.0.0`** |
| 2 | [PPT/Olympus4SWE-预答辩-12分钟.pptx](./PPT/Olympus4SWE-预答辩-12分钟.pptx) | 14 页预答辩可编辑 PPT（`P1–P10` 核心主线 + `P11–P14` 延伸要点，总控 `11:50`；封面 6 位成员实名，**全部 14 页讲稿均已写入原生备注 Speaker Notes**） | **已就绪**（逐页实图验收通过） |
| 3 | [PPT/Olympus4SWE-预答辩-12分钟.pdf](./PPT/Olympus4SWE-预答辩-12分钟.pdf) | 与 `.pptx` 同源导出的零跑版演示 PDF | **已就绪** |
| 4 | [PPT/SPEECH_SCRIPT.md](./PPT/SPEECH_SCRIPT.md) | `v1.0.0` 完整排练提词稿与逐页配速表（与 PPT 14 页原生备注同源） | **已就绪** |
| 5 | [PPT/build.js](./PPT/build.js) | 可复现 `pptxgenjs` 构建脚本（含 [PPT/eafont.py](./PPT/eafont.py) 与 [PPT/assets/](./PPT/assets/)） | **已就绪** |
| 6 | [演示视频/olympus4swe_v070_promo.mp4](./演示视频/olympus4swe_v070_promo.mp4) | **平台终版 1080p 演示成片**（`v0.7.0` 实录定版、`v1.0.0` 沿用；`68.3s` / `1m 08s`，`18.8 MB`，串联 Zeus 静默并发 → Council 议事 → Hermes 动态编排与隔离 PR/CI → Argus VisionQA → Nyx × KyMem 混合召回） | **已入库（首选平台视频）** |
| 7 | [演示视频/blacknote_showcase.mp4](./演示视频/blacknote_showcase.mp4) | **旗舰案例 BlackNote 终版 1080p 实机演示**（`64.3s` / `1m 04s`，`14.0 MB`，展示 65 篇瀑布流、FLIP 动效、F16 禅模式、F14 版本历史 Diff、LaTeX/Mermaid/Poll、FTS5 与 `288/288` CI 交付） | **已入库（首选案例视频）** |
| 8 | [演示视频/README.md](./演示视频/README.md) | 演示视频总索引（含上述两支 1080p 终版成片、保留的历史 `v0.6.0` 加长版 [olympus4swe_v060_promo.mp4](./演示视频/olympus4swe_v060_promo.mp4) 与 8 支盲测原始实录索引） | **已就绪** |
| 9 | [贡献分配表.csv](./贡献分配表.csv) | 团队成员贡献分配表（严格四字段：`成员,角色,贡献内容,贡献百分比`，UTF-8 无 BOM） | **已定稿（6 人实名，合计 100%）** |
| 10 | [工程笔记/01-区分目标与组件：放弃自研编码循环，专注上层编排与验证.md](./工程笔记/01-区分目标与组件：放弃自研编码循环，专注上层编排与验证.md) | 工程笔记 01：区分核心目标与可替换组件、删除内置编码循环（`#252`）、原生持久会话 + 本地只读 MCP 与外部驱动兼容成本（`#693`） | **已就绪** |
| 11 | [工程笔记/02-模型变强后精简工作流：从写死固定流程改为保留硬约束.md](./工程笔记/02-模型变强后精简工作流：从写死固定流程改为保留硬约束.md) | 工程笔记 02：三次大幅删减冗余流程（单 PR 净删 `9,269` 行）、生产态取消累计 Token 硬上限与 `_LoopStallGuard` 停滞检测 | **已就绪** |
| 12 | [工程笔记/03-多轮迭代防退化：独立测试审查、自动化架构检查与防泄漏评测.md](./工程笔记/03-多轮迭代防退化：独立测试审查、自动化架构检查与防泄漏评测.md) | 工程笔记 03：`Test-Diff` 独立测试审查、17 条 AST 架构检查 + 11 条 `DESIGN.md` 静态门禁与断公网防泄漏评测沙盒 | **已就绪** |
| 13 | [工程笔记/04-减少注意力消耗不靠隐藏信息：分开运行状态提示与交付结果核验.md](./工程笔记/04-减少注意力消耗不靠隐藏信息：分开运行状态提示与交付结果核验.md) | 工程笔记 04：分开运行状态提示与交付证据核验（L0/L1/L2）、双通道审批状态机与三轮布局重写 | **已就绪** |
| 14 | [工程笔记/05-将Computer-Use裁剪为纯视觉黑盒验收：交互与日志分离的取证实践.md](./工程笔记/05-将Computer-Use裁剪为纯视觉黑盒验收：交互与日志分离的取证实践.md) | 工程笔记 05：将 Computer Use 裁剪为交互端与日志取证端分离的纯视觉黑盒验收，并按需接入 `Argus`（`#728`） | **已就绪** |
| 15 | [工程笔记/06-为什么把记忆做成上下文系统：纯本地真源、每轮前置召回与盲审隔离.md](./工程笔记/06-为什么把记忆做成上下文系统：纯本地真源、每轮前置召回与盲审隔离.md) | 工程笔记 06：为什么不做外挂重型向量库而守住本地 Markdown、三通道 RRF 混合召回、每轮前置注入与 `Argus` 0% 盲审隔离（`#761`） | **已就绪** |

---

## 2. 案例项目与仓内技术文档索引

| 类别 | 链接 / 仓内路径 | 内容摘要 |
| :--- | :--- | :--- |
| **旗舰案例项目（独立公开仓）** | [`https://github.com/kyrie21z/blacknote`](https://github.com/kyrie21z/blacknote) | 由 Olympus4SWE 端到端持续演进构建的极简黑白 CS/AI 技术笔记社区（Node.js 24 零依赖全栈 + SQLite FTS5，65 篇图文笔记、FLIP 动效、纸白/墨黑双主题、Thread/Quote/`[[note]]`、离线 Mermaid/LaTeX/GFM、Poll & Community Notes、FTS5 DSL、`Ctrl+K`、SSE/DM、**F16 禅模式与排版记忆**、**F14 版本历史与行级 Diff 回滚**；累计 **6 个 CI 全绿 PR**，含真实并发 PR 冲突探测与自动解冲突返修，**`288/288` 自动化测试全绿** + 多轮 Argus VisionQA 零报错） |
| 平台 `v1.0.0` 关键核心演进 | PR `#759` · PR `#761` | **`#759`**：隔离 PR 分支交付 + `watch_pr_ci` 确定性 CI 守望与冲突返修闭环；**`#761`**：Nyx × KyMem 三通道混合召回与 Pre-Turn 确定性注入（24-query 评测 `R@1 85.7% → 100.0%`，Argus 盲审严格 `0%` 注入） |
| 项目门面与送审入口 | [../README.md](../README.md) | `## 送审` 置顶三段式入口 + 四大核心亮点 + 快速开始 |
| `v1.0.0` 发布归档与离线架构页 | [../docs/releases/v1.0.0/README.md](../docs/releases/v1.0.0/README.md) | `v1.0.0` 正式版发布说明与 BlackNote 实机验收证据；附 `v0.7.0` 离线交互式 [architecture-v07.html](../docs/releases/v0.7.0/architecture-v07.html) 与 [v06-to-v07-evolution.html](../docs/releases/v0.7.0/v06-to-v07-evolution.html) |
| 系统架构与设计原则 | [../docs/ARCHITECTURE.md](../docs/ARCHITECTURE.md) | 六实体权责边界、确定性控制面与 7 条 CI 机械架构不变量（17/17 守卫） |
| 完整技术手册与 UI 规范 | [../docs/GUIDE.md](../docs/GUIDE.md) · [../DESIGN.md](../DESIGN.md) | CLI / Web 工作台手册、外部驱动分级表与设计系统视觉不变量 |
| 历史版本归档与变更日志 | [../docs/releases/v0.7.0/README.md](../docs/releases/v0.7.0/README.md) · [../docs/releases/v0.6.0/README.md](../docs/releases/v0.6.0/README.md) · [../CHANGELOG.md](../CHANGELOG.md) | `v0.1.0 → v1.0.0` 完整演进轨迹与合并 PR 溯源 |

---

## 3. 《送审和提交准备-B.docx》标红硬要求逐项核对清单

### 【一】送审准备（GitHub + 群 `<过程记录表>`）

- **（1）群文件 `<过程记录表>` → Sheet `<TW团队项目>` 本组 `B3` 行**
  - [x] `TWGIT URL1 (WF4SE)`：填写平台公开仓 `https://github.com/kyrie21z/Olympus4SWE`。
  - [ ] `[上传前复核]` `TW GIT URL2 (SE PRJ)`：确认填写案例项目独立公开仓全地址 `https://github.com/kyrie21z/blacknote`（**必填**，确保仓库已公开可见）。
- **（2）平台 GitHub 根目录 `送审/`**
  - [x] 包含预答辩 PPT（[PPT/Olympus4SWE-预答辩-12分钟.pptx](./PPT/Olympus4SWE-预答辩-12分钟.pptx)）与同源 PDF（[PPT/Olympus4SWE-预答辩-12分钟.pdf](./PPT/Olympus4SWE-预答辩-12分钟.pdf)），**Word 标红要求「讲稿进备注」已落实**（全部 14 页均写入原生 Speaker Notes，与 [SPEECH_SCRIPT.md](./PPT/SPEECH_SCRIPT.md) 同源）。
  - [x] 包含全部辅助材料（两支终版 1080p 演示视频 `olympus4swe_v070_promo.mp4` 与 `blacknote_showcase.mp4`、6 篇工程笔记）与严格四字段 [贡献分配表.csv](./贡献分配表.csv)。
- **（3）平台仓根 `README.md` 新增 `## 送审` 章节**
  - [x] 置于 `## 核心亮点` 之前，完整包含：**预答辩 PPT 链接（必须）**、**案例项目 `BlackNote` 短介及独立公开仓链接（必须）**、两支终版 1080p 演示视频直链、6 篇工程笔记与 `贡献分配表.csv` 链接。

### 【二】提交准备（群文件 `<003Teamwork>/<B3>/`，Word 标红：`请参考B0严格执行`）

> 以下三项用于课程群目录 `<003Teamwork>/<B3>/` 最终归档（机器核查目录结构与打包边界，上传前须逐项复核）：

1. **代码（`code.zip`）**
   - [ ] `[提交前打包]` 基于平台仓 `main` 最新提交打包纯净源码快照 `code.zip`：
     - **严禁包含 `.git/` 历史目录**；
     - **严禁包含 `送审/` 目录**；
     - **严禁包含任何外部案例项目（`BlackNote` 已独立托管于 `https://github.com/kyrie21z/blacknote`，绝不打入 `code.zip`）**。
     - 推荐无污染打包命令：
       ```bash
       git archive --format=zip --output=/tmp/code.zip HEAD -- ':!送审'
       ```
2. **答辩（对应 Git `送审/` 全部材料）**
   - [ ] `[提交前核对]` 将定稿 `送审/` 下 PPT（`.pptx` + `.pdf`）、两支终版 1080p 演示视频（`olympus4swe_v070_promo.mp4` & `blacknote_showcase.mp4`）、6 篇工程笔记与索引完整上传至 `<003Teamwork>/<B3>/` 对应位置。
3. **贡献（`贡献分配表.csv`，Word 标红：`用B0的模版`）**
   - [ ] `[上传前人工复核]` 上传 [贡献分配表.csv](./贡献分配表.csv) 前，人工对照群文件 `B0` 模板最后核对一次表头字段（`成员,角色,贡献内容,贡献百分比`）、编码（UTF-8 无 BOM）与 6 位成员百分比之和严格为 `100%`。

---

## 4. 预答辩意见与答辩后修订记录

预答辩结束后，按评委与教师反馈在此留痕并同步更新对应 PR 与送审材料：

| 编号 | 评委 / 教师意见摘要 | 修订措施 | 关联 PR / 提交 | 状态 |
| :--- | :--- | :--- | :--- | :--- |
| 1 | `[待预答辩后补充]` | `[待补充]` | `[待补充]` | 待答辩后填写 |

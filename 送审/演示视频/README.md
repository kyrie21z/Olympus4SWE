# 演示视频与关键节点截图归档说明

本目录用于管理 **Olympus4SWE** 预答辩与送审所需的演示视频、Vision QA 实跑加速录屏及关键节点截图证据。配合总索引 [../README.md](../README.md)、[../预答辩PPT大纲-12分钟.md](../预答辩PPT大纲-12分钟.md) 与 [../工程笔记/05-把Computer-Use裁剪为纯视觉黑盒验收：VisionQA双平面取证实践.md](../工程笔记/05-把Computer-Use裁剪为纯视觉黑盒验收：VisionQA双平面取证实践.md) 使用。

---

## 1. 演示成片与归档清单（2 支 v0.7.0 终版 1080p 演示成片 + 历史 v0.6.0 总成片 + 8 支原始实录索引）

> **v0.7.0 终版双成片（1080p H.264，已入库，首选演示入口）**：
> - **平台终版宣传与功能总演示**：[olympus4swe_v070_promo.mp4](./olympus4swe_v070_promo.mp4)（`18.8 MB`，`1920x1080`，精准时长 `68.3s` / `1m 08s`）—— 紧凑呈现 **Zeus 静默主控与多项目并发 → Olympus Council 四角色议事剧场 → Hermes 动态波次拓扑与隔离 PR/CI 交付 → Argus 独立冷启动验货 + VisionQA 纯视觉取证 → Nyx × KyMem 跨轮混合召回** 全链路闭环。
> - **旗舰案例 BlackNote 实机交互演示**：[blacknote_showcase.mp4](./blacknote_showcase.mp4)（`14.0 MB`，`1920x1080`，精准时长 `64.3s` / `1m 04s`）—— 实机逐镜展示零依赖 Node.js 24 全栈黑白技术社区的 **65 篇图文瀑布流与 FLIP 共享元素动效 → 纸白/墨黑双主题与 F16 禅模式/排版记忆 → F14 版本历史与行级 Diff 回滚 → Thread/Quote/LaTeX/Mermaid/Poll & Community Notes → FTS5 DSL 与 `Ctrl+K` 命令面板 → `288/288` 全绿测试与并发 PR CI 交付**。

| 编号 | 文件名 / 产物 | 分辨率 / 精准时长 / 体积 | 核心亮点章节与覆盖内容 | 当前状态 |
| :--- | :--- | :---: | :--- | :--- |
| V-01 | [olympus4swe_v070_promo.mp4](./olympus4swe_v070_promo.mp4) | `1920x1080` / `68.3s` (`1m 08s`) / `18.8 MB` | **`v0.7.0` 平台终版宣传与功能总演示（首选）**：`00:00–00:14` Zeus 主控与多项目静默并发 → `00:14–00:28` Olympus Council 四方圆桌对齐 → `00:28–00:44` Hermes 动态波次拓扑、物理护栏与隔离 PR/CI 交付 → `00:44–00:58` Argus 独立验货与 VisionQA 实证画廊 → `00:58–01:08` Nyx × KyMem 混合召回与闭环收束 | **已入库（v0.7.0 首选主视频）** |
| V-02 | [blacknote_showcase.mp4](./blacknote_showcase.mp4) | `1920x1080` / `64.3s` (`1m 04s`) / `14.0 MB` | **旗舰案例 BlackNote 实机交互演示（首选）**：`00:00–00:14` 65 篇黑白图文瀑布流与 FLIP 动效 → `00:14–00:28` 纸白/墨黑切换、F16 禅模式与字号排版记忆 → `00:28–00:42` F14 版本历史与行级 Diff 一键回滚 → `00:42–00:54` 离线 LaTeX/Mermaid、投票 Poll、Community Notes 与 FTS5/`Ctrl+K` → `00:54–01:04` 移动端适配与 `288/288` CI 全绿交付 | **已入库（案例首选视频）** |
| V-00 | [olympus4swe_v060_promo.mp4](./olympus4swe_v060_promo.mp4) | `1920x1080` / `2m 04s` / `17.9 MB` | `v0.6.0` 历史加长版预答辩总成片（保留归档，兼容既有引用）：`H1` 四角色议事剧场 → `H2` 动态拓扑与物理护栏 → `H3` 独立验货证据宽窗 → `H4` Nyx 跨轮上下文完整闭环 | **已入库（历史归档保留）** |
| R-01 | 8 支核心原始 `.webm` 实录素材（下表第 4 节） | 合计 `136m 22s` | 2026-12-27 终轮全量盲测（`#558` + `#561`–`#584`，终态 `ad9c3ce`）实机录屏，保留于本地报告目录 `tests/evals/reports/vision_qa/20261227_after_558_565/` 作为历史盲测依据 | **已实录归档（仅索引，不入库）** |
| S-01 | `../PPT/assets/` 与 `../../docs/assets/v0.6.0/` 高清静图 | 8+ 张 1080p PNG/WebP | 议事剧场、L0/L2 工作台、独立验货证据、Nyx 跨轮上下文与 BlackNote 旗舰实机截图，作为演示现场零风险兜底素材 | **已入库就绪** |

---

## 2. 关键节点截图归档规范

截图统一放入本目录下的 `screenshots/` 子目录，分辨率保持 `1440x900`（1x CSS 缩放），采用统一编号前缀命名，便于工程笔记与 PPT 直接引用：

| 建议文件名 | 对应展示节点 | 核查要点 |
| :--- | :--- | :--- |
| `01-zeus-intake-align.png` | Zeus 主对话流与 Stage 1 四角色对齐 | 清晰展示需求输入与四角色讨论/规格预览 |
| `02-stage1-intent-guardrail.png` | Stage 1 意图护栏与自由修订核销（`#538`） | 展示修订后过期阻断项已清除，或 `accept_risk` L0 护栏确认态 |
| `03-hermes-handoff-live-orch.png` | 交棒 Hermes 后的连续信任流（`#534`/`#540`） | 展示活跃 `orch-*` 绑定进度条与「查看编排详情」入口 |
| `04-ariadne-l2-drilldown.png` | L2 Ariadne 编排详情深潜 | 展示 DAG 拓扑图、任务进度与检查器，证明可按需一钻到底 |
| `05-trust2-l0-receipt-card.png` | L0 交货验货回执卡（`#528`） | 展示一句话结论、通过/失败/未验证证据灯与下一步操作 |
| `06-trust2-l1-evidence-modal.png` | L1 独立验货证据宽窗（`#528`） | 展示逐条验收命令结果、真机运行截图与 Diff 证据 |
| `07-vision-qa-annotated-step.png` | Vision QA 纯视觉带标尺标注帧（`#536`） | 展示 `actor_image` / `act_image` 的 100px 坐标标尺、点击准星与中文字幕条 |
| `08-vision-qa-report-forensics.png` | Vision QA 报告与侧车取证（[report.py](../../tests/evals/vision_qa/report.py)） | 展示自动生成的 `report.md` 步骤轨迹表与 `sidecar_forensics.json` 统计 |

---

## 3. 体积控制与 Git 仓库归档规范

为避免大体积二进制视频导致 Git 仓库膨胀、拉取缓慢或触发 GitHub 单文件限制（100 MB），执行以下体积策略：

1. **仅精选终版总成片白名单入库（单支 `<= 20 MB`）**：
   - `.gitignore` 默认忽略 `送审/演示视频/` 下全部切片、原始录屏与渲染中间产物（`H1`–`H4/`、`.webm`、`.webp`、`capture/`、`render_work/`、`qa/`），仅白名单放行精选 1080p H.264 成片：`olympus4swe_v070_promo.mp4`（`18.8 MB`）、`blacknote_showcase.mp4`（`14.0 MB`）与历史保留成片 `olympus4swe_v060_promo.mp4`（`17.9 MB`）。
   - 如需二次压缩转码，可使用 H.264（MP4）编码并开启 `-movflags +faststart`，示例命令：
     ```bash
     ffmpeg -i input.webm -c:v libx264 -crf 28 -preset slow -r 20 -movflags +faststart -an output.mp4
     ```
2. **超出 20 MB 改走 GitHub Release 附件链接**：
   - 若高清成片压缩后仍超过 `20 MB`，不要直接 `git add` 进主分支，改为上传至本仓库对应的 GitHub Release 资产（如 `v0.3.0-submission`），并在本文件下表填入公开可访问的 Release 下载直链，同时仅将轻量化截图放入 `screenshots/`。
3. **录屏与截图脱敏检查（提交前必做）**：
   - 检查视频与截图画面中是否露出个人用户名绝对路径、终端环境变量、API Key、Token 或无关个人浏览器标签页；如有露出必须裁剪、打码或重录后再归档。

---

## 4. 2026-12-27 已实录的 8 支核心 `.webm` 演示与盲测视频索引

> **仓库边界说明**：以下 8 支原始 `.webm` 录屏单支体积为 `69.6 MB`–`403.7 MB`（合计约 `1.19 GB`），**不提交进 Git 仓库**，仅保留于本地项目根相对路径 `tests/evals/reports/vision_qa/20261227_after_558_565/<Journey>/video.webm`（同目录附带 `report.md`、`sidecar_forensics.json` 与逐帧 `steps/*_actor.png`）。答辩前按第 3 节规范剪辑压缩为 MP4 或挂载至 GitHub Release 链接。
>
> 如需制作 Before / After 对比片段，本地对照基线位于 `tests/evals/reports/vision_qa/20261227_before_c0ee4e3/J2_blacknote_before/`（基线 `c0ee4e3`）及 `tests/evals/reports/vision_qa/20261227_after_548/J2_blacknote_delivery_verify/`（PR `#561` 前 0 截图现场）。

| 序号 | Journey ID（相对项目根路径） | 时长 / 步数 | 体积 | 核心画面亮点 | 12 分钟答辩 PPT 精选切片建议 |
| :---: | :--- | :---: | :---: | :--- | :--- |
| 1 | `J3_blacknote_green_delivery`<br>`tests/evals/reports/vision_qa/20261227_after_558_565/J3_blacknote_green_delivery/video.webm` | `38m 59s` / `113 步` | `403.7 MB` | `os_bwrap` 独立验收 `11/11 PASS`（0 项未验证），L1 证据宽窗逐页展示 `27` 张实机运行截图与 `6` 份脱敏日志，队列互斥计数与 3 阶段条对齐 | **V-01 主切片（45–60s）**：加速等待段，重点展示 Zeus 交棒、L0 绿灯回执卡与 L1 截图画廊切换 |
| 2 | `J4_blacknote_app_e2e`<br>`tests/evals/reports/vision_qa/20261227_after_558_565/J4_blacknote_app_e2e/video.webm` | `7m 57s` / `58 步` | `70.0 MB` | 交付产物 `BlackNote` 实机 `7/7` 用户旅程全过（增删改查、标签、导出与 `systemctl --user restart` 重启后数据持久化），`forensics = 0` | **V-01 结尾切片（20–25s）**：展示「交付物可真跑、重启不丢数据」的最终验收画面 |
| 3 | `J5_1_pstack_bugfix_after_569_572`<br>`tests/evals/reports/vision_qa/20261227_after_558_565/J5_1_pstack_bugfix_after_569_572/video.webm` | `9m 05s` / `32 步` | `69.6 MB` | `pstack_bugfix` 端到端修复（`3m 39s`），STAGE 04/05/06 全 `1/1`，修复 `C#`/`F#` 与 `snake_case` 摘要提取，单测 `42 → 46`，`forensics = 0` | **V-02 起始切片（15–20s）**：保留 100px 标尺准星与字幕条，演示纯视觉盲测驱动定位与修复 |
| 4 | `J5_2_pstack_craft`<br>`tests/evals/reports/vision_qa/20261227_after_558_565/J5_2_pstack_craft/video.webm` | `11m 57s` / `42 步` | `92.7 MB` | `pstack_craft` 6 阶段全亮（`explore → architect → build → hygiene → interrogate(Momus) → verify_surface`，`5m 01s`），交付阅读时长与 `/`、`Escape` 快捷键，单测 `46 → 57` | **V-02 多阶段切片（10–15s）**：截取 6 阶段进度条全亮与 Momus 冷启动复核绿灯 |
| 5 | `J5_3_pstack_arena`<br>`tests/evals/reports/vision_qa/20261227_after_558_565/J5_3_pstack_arena/video.webm` | `17m 19s` / `60 步` | `135.7 MB` | `pstack_arena` 并行双候选真实 `winner_plus_graft`（`6m 37s`）：`cand_2`（`9.35`）胜过 `cand_1`（`8.71`）并嫁接 `mrr === 1` 断言，交付 516 行 `src/search.js`，单测 `57 → 66` | **架构亮点切片（15–20s）**：展示双候选竞争评分与 `arena.grafted` 跨方案嫁接事件 |
| 6 | `J5_4_pstack_hillclimb`<br>`tests/evals/reports/vision_qa/20261227_after_558_565/J5_4_pstack_hillclimb/video.webm` | `25m 05s` / `86 步` | `209.6 MB` | `bwrap` 沙盒内 5 轮 500 笔记真实基准爬坡（二轮 `8m 06s`）：Iter 1 退步自动回退，Iter 2–5 连续保留，`12.187 ms → 7.070 ms`（沙盒 `1.72x` / 主仓 `1.63x`） | **量化高潮切片（20–25s）**：突出退步自动回退与 5 轮实测 `1.72x` 性能提升 |
| 7 | `J5_5_investigate_fast_patch`<br>`tests/evals/reports/vision_qa/20261227_after_558_565/J5_5_investigate_fast_patch/video.webm` | `13m 16s` / `50 步` | `109.5 MB` | Turn A `investigate` 只读调查护栏（`98s` 零改仓精准定位 `src/app.js` 缺失 `HEAD` 处理）；Turn B 现场捕获 `_spec_forbidden_paths` P0 阻断 | **护栏对照切片前半（10–15s）**：展示「只查不改」只读护栏与纯视觉盲测抓真 Bug 过程 |
| 8 | `J5_5_fast_patch_after_582`<br>`tests/evals/reports/vision_qa/20261227_after_558_565/J5_5_fast_patch_after_582/video.webm` | `12m 43s` / `49 步` | `97.7 MB` | PR `#582`/`#584` 修复后的 `repo_fast_patch` 复验（`2m 58s`，Attempt `1/3` 一次通过，`+49/-2` 严格控界），Argus 冷启动复核通过，单测 `66 → 67/67` | **护栏对照切片后半（15s）**：与第 7 支拼接为「捕障 → 提 PR 修复 → 一次通过」完整对照 |

### 已入库完整成片速查

| 编号 | 资产名称 | 存储方式（仓内路径） | 分辨率 / 精准时长 / 体积 | 覆盖内容 |
| :--- | :--- | :--- | :---: | :--- |
| V-01 | `v0.7.0` 平台终版宣传与功能总演示 | [olympus4swe_v070_promo.mp4](./olympus4swe_v070_promo.mp4) | `1920x1080` / `68.3s` (`1m 08s`) / `18.8 MB` | Zeus 多项目并发 → Council 议事 → Hermes 编排与 PR/CI 交付 → Argus VisionQA 验货 → Nyx × KyMem 混合召回 |
| V-02 | 旗舰案例 BlackNote 实机交互演示 | [blacknote_showcase.mp4](./blacknote_showcase.mp4) | `1920x1080` / `64.3s` (`1m 04s`) / `14.0 MB` | 65 篇黑白社区瀑布流、FLIP 动效、F16 禅模式、F14 版本历史 Diff、LaTeX/Mermaid/Poll、FTS5 与 `288/288` CI 交付 |
| V-00 | `v0.6.0` 历史加长版预答辩总成片 | [olympus4swe_v060_promo.mp4](./olympus4swe_v060_promo.mp4) | `1920x1080` / `2m 04s` / `17.9 MB` | `H1` 议事剧场 → `H2` 动态拓扑与物理护栏 → `H3` 独立验货证据 → `H4` Nyx 跨轮上下文完整闭环 |

# 演示视频与关键节点截图归档说明

本目录用于管理 **Olympus4SWE** 预答辩与送审所需的演示视频、Vision QA 实跑加速录屏及关键节点截图证据。配合总索引 [../README.md](../README.md)、[../预答辩PPT大纲-12分钟.md](../预答辩PPT大纲-12分钟.md) 与 [../工程笔记/05-把Computer-Use裁剪为纯视觉黑盒验收：VisionQA双平面取证实践.md](../工程笔记/05-把Computer-Use裁剪为纯视觉黑盒验收：VisionQA双平面取证实践.md) 使用。

---

## 1. 录制清单（共 2 支答辩成片 + 8 支原始实录素材 + 1 套静态截图包）

| 编号 | 文件名 / 产物 | 目标时长 | 核心覆盖内容 | 当前状态 |
| :--- | :--- | :---: | :--- | :--- |
| V-01 | `01-主流程端到端演示.mp4` | 2.0–2.5 min | 基于 `J3` 与 `J4` 原始实录剪辑：Zeus 交棒 Hermes → 活跃 `orch-*` 编排进度与 Ariadne 详情深潜 → 独立验货 L0 绿灯回执卡与 L1 证据宽窗（`11/11 PASS`、27 张实机截图）→ `blacknote-v2` 实机 `7/7` 旅程持久化验收 | 原始实录已就绪，待答辩前剪辑压缩或挂 Release |
| V-02 | `02-纯视觉零接口QA实跑加速录屏.mp4` | 1.0–1.5 min | 基于 Step 5（`J5_1`–`J5_5`）纯视觉零接口黑盒实录剪辑：保留 `1440x900` 视角、100px 标尺准星与字幕条，4x–8x 加速等待段，展示 5 类工作流 `5/5 PASS` 与 `report.md` / `sidecar_forensics.json` 零报错取证 | 原始实录已就绪，待答辩前剪辑压缩或挂 Release |
| R-01 | 8 支核心原始 `.webm` 实录素材（下表第 4 节） | 合计 `136m 22s` | 2026-12-27 终轮全量盲测（`#558` + `#561`–`#584`，终态 `ad9c3ce`）实机录屏，存放于本地报告目录 `tests/evals/reports/vision_qa/20261227_after_558_565/` | **已实录完成（8/8 归档索引已回填）** |
| S-01 | `screenshots/` 静态证据截图包 | 6–8 张 PNG | 见下方第 2 节规范，可从上述实录各目录的 `steps/*_actor.png` 脱敏精选导出，作为演示现场防翻车兜底素材 | 待答辩前精选导出 |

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

1. **优先压缩后小体积入库（`<= 15 MB / 支`）**：
   - 使用 H.264（MP4）编码，分辨率控制在 `1440x900` 或 `1280x720`，帧率 `15–24 fps`（UI 操作录屏 15 fps 已足够清晰），示例转码命令：
     ```bash
     ffmpeg -i input.webm -c:v libx264 -crf 28 -preset slow -r 20 -movflags +faststart -an 02-纯视觉零接口QA实跑加速录屏.mp4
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
| 2 | `J4_blacknote_app_e2e`<br>`tests/evals/reports/vision_qa/20261227_after_558_565/J4_blacknote_app_e2e/video.webm` | `7m 57s` / `58 步` | `70.0 MB` | 交付产物 `blacknote-v2` 实机 `7/7` 用户旅程全过（增删改查、标签、导出与 `systemctl --user restart` 重启后数据持久化），`forensics = 0` | **V-01 结尾切片（20–25s）**：展示「交付物可真跑、重启不丢数据」的最终验收画面 |
| 3 | `J5_1_pstack_bugfix_after_569_572`<br>`tests/evals/reports/vision_qa/20261227_after_558_565/J5_1_pstack_bugfix_after_569_572/video.webm` | `9m 05s` / `32 步` | `69.6 MB` | `pstack_bugfix` 端到端修复（`3m 39s`），STAGE 04/05/06 全 `1/1`，修复 `C#`/`F#` 与 `snake_case` 摘要提取，单测 `42 → 46`，`forensics = 0` | **V-02 起始切片（15–20s）**：保留 100px 标尺准星与字幕条，演示纯视觉盲测驱动定位与修复 |
| 4 | `J5_2_pstack_craft`<br>`tests/evals/reports/vision_qa/20261227_after_558_565/J5_2_pstack_craft/video.webm` | `11m 57s` / `42 步` | `92.7 MB` | `pstack_craft` 6 阶段全亮（`explore → architect → build → hygiene → interrogate(Momus) → verify_surface`，`5m 01s`），交付阅读时长与 `/`、`Escape` 快捷键，单测 `46 → 57` | **V-02 多阶段切片（10–15s）**：截取 6 阶段进度条全亮与 Momus 冷启动复核绿灯 |
| 5 | `J5_3_pstack_arena`<br>`tests/evals/reports/vision_qa/20261227_after_558_565/J5_3_pstack_arena/video.webm` | `17m 19s` / `60 步` | `135.7 MB` | `pstack_arena` 并行双候选真实 `winner_plus_graft`（`6m 37s`）：`cand_2`（`9.35`）胜过 `cand_1`（`8.71`）并嫁接 `mrr === 1` 断言，交付 516 行 `src/search.js`，单测 `57 → 66` | **架构亮点切片（15–20s）**：展示双候选竞争评分与 `arena.grafted` 跨方案嫁接事件 |
| 6 | `J5_4_pstack_hillclimb`<br>`tests/evals/reports/vision_qa/20261227_after_558_565/J5_4_pstack_hillclimb/video.webm` | `25m 05s` / `86 步` | `209.6 MB` | `bwrap` 沙盒内 5 轮 500 笔记真实基准爬坡（二轮 `8m 06s`）：Iter 1 退步自动回退，Iter 2–5 连续保留，`12.187 ms → 7.070 ms`（沙盒 `1.72x` / 主仓 `1.63x`） | **量化高潮切片（20–25s）**：突出退步自动回退与 5 轮实测 `1.72x` 性能提升 |
| 7 | `J5_5_investigate_fast_patch`<br>`tests/evals/reports/vision_qa/20261227_after_558_565/J5_5_investigate_fast_patch/video.webm` | `13m 16s` / `50 步` | `109.5 MB` | Turn A `investigate` 只读调查护栏（`98s` 零改仓精准定位 `src/app.js` 缺失 `HEAD` 处理）；Turn B 现场捕获 `_spec_forbidden_paths` P0 阻断 | **护栏对照切片前半（10–15s）**：展示「只查不改」只读护栏与纯视觉盲测抓真 Bug 过程 |
| 8 | `J5_5_fast_patch_after_582`<br>`tests/evals/reports/vision_qa/20261227_after_558_565/J5_5_fast_patch_after_582/video.webm` | `12m 43s` / `49 步` | `97.7 MB` | PR `#582`/`#584` 修复后的 `repo_fast_patch` 复验（`2m 58s`，Attempt `1/3` 一次通过，`+49/-2` 严格控界），Argus 冷启动复核通过，单测 `66 → 67/67` | **护栏对照切片后半（15s）**：与第 7 支拼接为「捕障 → 提 PR 修复 → 一次通过」完整对照 |

### 答辩成片与 Release 挂载索引（剪辑完成后填写）

| 编号 | 资产名称 | 存储方式（仓内路径 / GitHub Release 链接） | 时长 / 体积 | 录制基线提交 |
| :--- | :--- | :--- | :--- | :--- |
| V-01 | 主流程端到端演示成片 | `[待补充：剪辑压缩或挂 GitHub Release 链接]` | `[待补充]` | `ad9c3ce` |
| V-02 | 纯视觉零接口 QA 实跑加速成片 | `[待补充：剪辑压缩或挂 GitHub Release 链接]` | `[待补充]` | `ad9c3ce` |
| S-01 | 关键节点截图包（`screenshots/`） | `[待补充：从 steps/*_actor.png 精选脱敏导出]` | `[待补充]` | `ad9c3ce` |

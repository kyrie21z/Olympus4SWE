# 演示视频说明（1080p 终版交付）

本目录归档 **Olympus4SWE** 课程预答辩与最终送审的两支 1080p H.264 终版演示视频，分别覆盖平台全链路能力演示与旗舰案例项目实机交付演示。配合送审总索引 [../README.md](../README.md)、排练提词稿 [../PPT/SPEECH_SCRIPT.md](../PPT/SPEECH_SCRIPT.md) 与 [../工程笔记/05-将Computer-Use裁剪为纯视觉黑盒验收：交互与日志分离的取证实践.md](../工程笔记/05-将Computer-Use裁剪为纯视觉黑盒验收：交互与日志分离的取证实践.md) 查阅。

---

## 1. 两支终版 1080p 演示视频清单

| 编号 | 视频文件 | 规格（分辨率 / 时长 / 体积） | 核心章节与展示内容 | 状态 |
| :--- | :--- | :---: | :--- | :--- |
| V-01 | [olympus4swe_v070_promo.mp4](./olympus4swe_v070_promo.mp4) | `1920x1080` / `68.3s` (`1m 08s`) / `18.8 MB` | **平台终版宣传与功能总演示**：`00:00–00:14` Zeus 主控与多项目静默并发 → `00:14–00:28` Olympus Council 四方圆桌对齐 → `00:28–00:44` Hermes 动态波次拓扑、物理护栏与隔离 PR/CI 交付 → `00:44–00:58` Argus 独立验货与 VisionQA 实证画廊 → `00:58–01:08` Nyx × KyMem 混合召回与闭环收束 | **终版已入库（首选平台视频）** |
| V-02 | [blacknote_showcase.mp4](./blacknote_showcase.mp4) | `1920x1080` / `64.3s` (`1m 04s`) / `14.0 MB` | **旗舰案例 BlackNote 实机交互演示**：`00:00–00:14` 65 篇黑白图文瀑布流与 FLIP 动效 → `00:14–00:28` 纸白/墨黑双主题、F16 禅模式与字号排版记忆 → `00:28–00:42` F14 版本历史与行级 Diff 一键回滚 → `00:42–00:54` 离线 LaTeX/Mermaid、投票 Poll、Community Notes 与 FTS5/`Ctrl+K` → `00:54–01:04` 移动端适配与 `288/288` CI 全绿交付 | **终版已入库（首选案例视频）** |

---

## 2. 分镜导览

### V-01：平台终版演示（[olympus4swe_v070_promo.mp4](./olympus4swe_v070_promo.mp4)）

- **主线定位**：紧凑呈现 Olympus4SWE 六实体协同闭环（`v0.7.0` 实录定版、`v1.0.0` 沿用）。
- **关键片段**：
  1. `00:00–00:14` — **Zeus 静默主控与多项目并发**：单工作台并行推进多个工程项目，不干扰主线上下文；
  2. `00:14–00:28` — **Olympus Council 四方圆桌对齐**：开工前主持、调研、逻辑与反方交叉挑刺并冻结验收口径；
  3. `00:28–00:44` — **Hermes 动态波次与物理护栏**：按 `write_scope` 隔离调度外部驱动，自动创建隔离 PR 并守望 CI；
  4. `00:44–00:58` — **Argus 独立冷启动验货 + VisionQA**：零上下文隔离复验与纯视觉黑盒取证画廊；
  5. `00:58–01:08` — **Nyx × KyMem 跨轮混合召回**：任务交付后沉淀本地经验，并在下一轮确定性召回生效。

### V-02：旗舰案例实机演示（[blacknote_showcase.mp4](./blacknote_showcase.mp4)）

- **主线定位**：展示由 Olympus4SWE 端到端持续演进交付的独立公开仓项目 **BlackNote**（[`https://github.com/kyrie21z/blacknote`](https://github.com/kyrie21z/blacknote)，Node.js 24 零依赖全栈 + SQLite FTS5）。
- **关键片段**：
  1. `00:00–00:14` — 65 篇图文笔记瀑布流与 FLIP 共享元素动效；
  2. `00:14–00:28` — 纸白/墨黑双主题切换、F16 禅模式与排版偏好持久化；
  3. `00:28–00:42` — F14 版本历史时间线与行级 Diff 一键回滚；
  4. `00:42–00:54` — 离线 LaTeX / Mermaid / GFM 渲染、投票 Poll、Community Notes 与 FTS5 DSL / `Ctrl+K` 命令面板；
  5. `00:54–01:04` — 响应式移动端视图与 `288/288` 自动化测试全绿 + 并发 PR CI 交付实证。

---

## 3. 归档边界说明

- 本目录仅入库上述两支 1080p H.264 终版成片（单支均 `< 20 MB`），`.gitignore` 默认忽略本目录下其余原始录屏、切片与渲染中间产物（`*.webm`、`*.webp`、`capture/`、`render_work/`、`qa/` 等），仅白名单放行 `olympus4swe_v070_promo.mp4` 与 `blacknote_showcase.mp4`。
- 历史 `v0.6.0` 加长版演示视频已留存于 Git 历史及 `v1.0.0` tag；仓内高清静图与动图素材见 [../../docs/assets/v1.0.0/](../../docs/assets/v1.0.0/) 与 [../../docs/assets/v0.6.0/](../../docs/assets/v0.6.0/)。

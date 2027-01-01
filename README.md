<p align="center">
  <img src="docs/assets/olympus-hero-banner.png" width="100%" alt="Olympus4SWE — Relieve Attention × Build Trust · 一款让你敢撒手的工程系统" />
</p>

<p align="center">
  <strong>保护人类注意力，凭独立验货交付，让经验跨轮自动生效——真正让你敢撒手的工程系统。</strong><br />
  面向多项目的开源软件工程工作台：统一调度 <code>pi</code> 与 <code>antigravity</code> 等外部编码代理，隔离并发开发、独立复验并复用跨轮经验。
</p>

<p align="center">
  <a href="#送审">送审</a> ·
  <a href="#核心亮点">核心亮点</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="docs/ARCHITECTURE.md">技术架构</a> ·
  <a href="docs/releases/v0.7.0/README.md">发布归档</a>
</p>

<p align="center">
  <img src="docs/assets/v0.6.0/hero-workbench.png" width="100%" alt="Olympus4SWE 多项目软件工程工作台全景" />
</p>

---

## 送审

> 本章节对应《软件工程与项目实践》课程送审要求（小组 **`B3`**），汇集预答辩 PPT、平台与案例终版演示视频、独立案例项目公开仓及全部辅助材料索引；完整清单与群文件提交核对项见 [送审/README.md](送审/README.md)。

### 1. 预答辩 PPT 与演示视频

- **预答辩 PPT（讲稿已写入每页原生备注）**：[Olympus4SWE-预答辩-12分钟.pptx](送审/PPT/Olympus4SWE-预答辩-12分钟.pptx)（14 页，`P1–P10` 核心主线 + `P11–P14` 延伸要点，总控 `11:50`） · [同源零跑版 PDF](送审/PPT/Olympus4SWE-预答辩-12分钟.pdf) · [排练提词稿](送审/PPT/SPEECH_SCRIPT.md)
- **平台终版演示视频（1080p）**：[olympus4swe_v070_promo.mp4](送审/演示视频/olympus4swe_v070_promo.mp4)（`1m 08s`，串联 Zeus 静默多项目并发 → Olympus Council 四角色议事剧场 → Hermes 动态编排与隔离 PR/CI 交付 → Argus 独立验货 + VisionQA 取证 → Nyx × KyMem 混合召回）
- **案例实机演示视频（1080p）**：[blacknote_showcase.mp4](送审/演示视频/blacknote_showcase.mp4)（`1m 04s`，展示 BlackNote 65 篇瀑布流、FLIP 动效、F16 禅模式与 F14 版本历史 Diff、LaTeX/Mermaid/Poll、FTS5 与 `288/288` CI 全绿交付） · [演示视频与实录总索引](送审/演示视频/README.md)

### 2. 案例项目：BlackNote（独立公开仓）

- **公开仓库**：[`https://github.com/kyrie21z/blacknote`](https://github.com/kyrie21z/blacknote)（对应课程群文件 `<过程记录表>` → `<TW团队项目>` `B3` 行 `TW GIT URL2 (SE PRJ)`）
- **项目简介**：**BlackNote** 是由 Olympus4SWE 跨 `v0.2.0 → v0.7.0` 端到端持续演进构建的极简黑白 CS / AI 技术笔记社区。系统基于 **Node.js 24 零外部依赖全栈**（`node:http` + 内置 `node:sqlite` / FTS5 + `node:test` + 原生 ESM 前端），落地了 65 篇技术笔记与 FLIP 共享元素动效、纸白/墨黑双主题、多图轮播与离线 LaTeX / Mermaid / GFM 渲染、投票 Poll 与 Community Notes 跨视角勘误、FTS5 高级检索 DSL 与 `Ctrl+K` 命令面板、**F16 禅模式与排版记忆**、**F14 版本历史与行级 Diff 回滚**；全程走 GitHub 标准 `Issue → PR → CI` 规范流程（含并发 PR 冲突探测与自动解冲突返修），达成 **`288/288` 自动化测试全绿**与多轮 Argus VisionQA 零报错取证。

### 3. 辅助材料、工程笔记与贡献分配表

- **送审总索引与提交核对清单**：[送审/README.md](送审/README.md)
- **团队贡献分配表**：[送审/贡献分配表.csv](送审/贡献分配表.csv)（严格四字段 `成员,角色,贡献内容,贡献百分比`，UTF-8 无 BOM，6 位成员合计 `100%`）
- **6 篇跨项目可迁移工程笔记**：
  1. [01-区分目标与组件：放弃自研编码循环，专注上层编排与验证](送审/工程笔记/01-区分目标与组件：放弃自研编码循环，专注上层编排与验证.md)
  2. [02-模型变强后精简工作流：从写死固定流程改为保留硬约束](送审/工程笔记/02-模型变强后精简工作流：从写死固定流程改为保留硬约束.md)
  3. [03-多轮迭代防退化：独立测试审查、自动化架构检查与防泄漏评测](送审/工程笔记/03-多轮迭代防退化：独立测试审查、自动化架构检查与防泄漏评测.md)
  4. [04-减少注意力消耗不靠隐藏信息：分开运行状态提示与交付结果核验](送审/工程笔记/04-减少注意力消耗不靠隐藏信息：分开运行状态提示与交付结果核验.md)
  5. [05-将 Computer Use 裁剪为纯视觉黑盒验收：交互与日志分离的取证实践](送审/工程笔记/05-将Computer-Use裁剪为纯视觉黑盒验收：交互与日志分离的取证实践.md)
  6. [06-为什么把记忆做成上下文系统：纯本地真源、每轮前置召回与盲审隔离](送审/工程笔记/06-为什么把记忆做成上下文系统：纯本地真源、每轮前置召回与盲审隔离.md)
- **v0.7.0 归档与离线架构页**：[v0.7.0 发布归档](docs/releases/v0.7.0/README.md) · [v0.7.0 架构全览 (离线 HTML)](docs/releases/v0.7.0/architecture-v07.html) · [v0.6 → v0.7 演进对比 (离线 HTML)](docs/releases/v0.7.0/v06-to-v07-evolution.html)

---

## 核心亮点

<table>
  <tr>
    <td width="34%" valign="middle">
      <h3>开工前多视角对齐<br />（Olympus Council）</h3>
      <p>写代码前，主持、调研、逻辑与反方四位角色围桌并行拆解需求，针对遗漏边界交叉挑刺。</p>
      <p>待你确认冻结验收标准后再进入隔离开发，从源头减少返工。</p>
      <p><a href="docs/ARCHITECTURE.md">了解架构与对齐机制 →</a></p>
    </td>
    <td width="66%" valign="middle">
      <img src="docs/assets/v0.6.0/feature-council-theater.webp" width="100%" alt="Olympus Council 四方圆桌讨论与交叉挑刺动图" />
    </td>
  </tr>
</table>

<table>
  <tr>
    <td width="66%" valign="middle">
      <img src="docs/assets/v0.6.0/feature-l2-cockpit.webp" width="100%" alt="按需下钻的动态波次执行拓扑与实时任务驾驶舱动图" />
    </td>
    <td width="34%" valign="middle">
      <h3>安静并发，按需下钻<br />（Zeus &amp; Hermes）</h3>
      <p>多项目共享同一个 Zeus 主控界面，在独立工作区与分片状态库中并行推进，不抢锁、不串上下文。</p>
      <p>平时保持克制留白，点开任务卡片即可展开动态波次执行拓扑与 Argus 验货护栏。</p>
      <p><a href="docs/GUIDE.md">查看多项目并发与技术手册 →</a></p>
    </td>
  </tr>
</table>

<table>
  <tr>
    <td width="34%" valign="middle">
      <h3>冷启动独立验货与交付<br />（Argus）</h3>
      <p>写代码与验货彼此隔离：独立进程冷启动真实服务，结合 VisionQA 纯视觉核验验收标准、隐蔽边界与冷重启持久化。</p>
      <p>完工后自动向主控区带图汇报并附上打勾清单与截图画廊；连续两轮未过自动止损，交由人类拍板。</p>
      <p><a href="docs/releases/v0.7.0/README.md">查看 v0.7.0 实机验收报告 →</a></p>
    </td>
    <td width="66%" valign="middle">
      <img src="docs/assets/v0.6.0/feature-verify-evidence.webp" width="100%" alt="独立验货完整证据包与真实截图画廊动图" />
    </td>
  </tr>
</table>

<table>
  <tr>
    <td width="66%" valign="middle">
      <img src="docs/assets/v0.6.0/feature-nyx-evolve.webp" width="100%" alt="Nyx 上下文系统本地 Markdown 经验面板动图" />
    </td>
    <td width="34%" valign="middle">
      <h3>跨轮上下文进化<br />（Nyx）</h3>
      <p>采用本地可读 Markdown 提炼层与 SQLite 原始对话底账双轨存储，自动沉淀验收进展与返工教训。</p>
      <p>下一轮开工按层级权限隔离并按上限自动召回项目摘要与避坑规则，同类问题在设计阶段即被拦截。</p>
      <p><a href="docs/releases/v0.7.0/architecture-v07.html">查看 v0.7.0 离线架构全览 →</a></p>
    </td>
  </tr>
</table>

---

## 快速开始

需要 **Python 3.13+**、[`uv`](https://docs.astral.sh/uv/)、**Git** 及至少一个外部编码代理 CLI（推荐 `pi` 或 `antigravity`；无需 Node 即可运行内置 Web 工作台）。

```bash
git clone https://github.com/kyrie21z/Olympus4SWE.git
cd Olympus4SWE
uv sync --locked
uv run olympus serve
```

在浏览器打开 `http://127.0.0.1:8765` 即可使用。完整命令行用法、驱动配置与故障排查见 [docs/GUIDE.md](docs/GUIDE.md)。

---

## 深入了解与工程实证

| 主题 | 文档与实证入口 |
| :--- | :--- |
| **系统架构与离线交互页** | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · [v0.7.0 架构全览 (HTML)](docs/releases/v0.7.0/architecture-v07.html) · [v0.6 → v0.7 演进对比 (HTML)](docs/releases/v0.7.0/v06-to-v07-evolution.html) · [v0.6.0 历史架构 (HTML)](docs/releases/v0.6.0/architecture-v06.html) · [架构全景图](docs/assets/v0.6.0/architecture-v06-overview.png) |
| **v0.7.0 发布归档与实机验收** | [docs/releases/v0.7.0/README.md](docs/releases/v0.7.0/README.md) · [Zeus 自动带图汇报实拍](docs/assets/v0.7.0/zeus-auto-report-light.png) · [L2 动态波次 DAG 实拍](docs/assets/v0.7.0/zeus-l2-wave-dag.png) · [v0.6.0 历史归档](docs/releases/v0.6.0/README.md) · [CHANGELOG.md](CHANGELOG.md) |
| **技术手册与 CLI 参考** | [docs/GUIDE.md](docs/GUIDE.md) |
| **界面设计系统与视觉不变量** | [DESIGN.md](DESIGN.md) |
| **开发规范、术语表与协议** | [AGENTS.md](AGENTS.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [GLOSSARY.md](GLOSSARY.md) · MIT [LICENSE](LICENSE) |

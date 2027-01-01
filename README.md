<p align="center">
  <img src="docs/assets/olympus-hero-banner.png" width="100%" alt="Olympus4SWE — Relieve Attention × Build Trust · 一款让你敢撒手的工程系统" />
</p>

<p align="center">
  <strong>保护人类注意力，凭独立验货交付，让经验跨轮自动生效——真正让你敢撒手的工程系统。</strong><br />
  面向多项目的开源软件工程工作台：统一调度 <code>pi</code> 与 <code>antigravity</code> 等外部编码代理，隔离并发开发、独立复验并复用跨轮经验。
</p>

<p align="center">
  <a href="#核心亮点">核心亮点</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="docs/ARCHITECTURE.md">技术架构</a> ·
  <a href="docs/releases/v0.7.0/README.md">发布归档</a>
</p>

<p align="center">
  <img src="docs/assets/v0.6.0/hero-workbench.png" width="100%" alt="Olympus4SWE 多项目软件工程工作台全景" />
</p>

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

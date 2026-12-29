<p align="center">
  <img src="web/src/assets/favicon.svg" width="56" height="56" alt="Olympus4SWE" />
</p>

<h1 align="center">Olympus4SWE</h1>

<p align="center">
  <strong>保护人类注意力，凭独立验货交付，让经验跨轮自动生效。</strong><br />
  面向多项目的开源软件工程工作台：统一调度 <code>pi</code> 与 <code>antigravity</code> 等外部编码代理，隔离并发开发、独立复验并复用跨轮经验。
</p>

<p align="center">
  <a href="#核心亮点">核心亮点</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="docs/ARCHITECTURE.md">技术架构</a> ·
  <a href="docs/releases/v0.6.0/README.md">发布归档</a>
</p>

<p align="center">
  <img src="docs/assets/v0.6.0/hero-workbench.png" width="100%" alt="Olympus4SWE 多项目软件工程工作台全景" />
</p>

---

## 你能得到什么

- **开工前多视角挑刺**：先由四位评审角色并行拆解需求并交叉质疑，把边界与验收标准谈透再写代码。
- **一个对话框管多个项目**：在同一个 Zeus 界面同时推进多个仓库，各跑各的隔离工作区，互不干扰。
- **平时安静，按需下钻**：日常只看简洁对话与待拍板事项，需要排查时一键展开完整任务拓扑与日志。
- **独立冷启动验货**：写代码与验货彼此隔离，由独立进程拉起真实服务与浏览器逐项核验并附带截图证据。
- **经验跨轮自动生效**：个人偏好、项目摘要与踩过的坑都存成本地 Markdown，下一轮需求对齐自动带入。

---

## 核心亮点

<table>
  <tr>
    <td width="46%" valign="middle">
      <h3>开工前多视角对齐（Olympus Council）</h3>
      <p>写第一行代码之前，主持、调研、逻辑与反方四位角色围桌并行拆解需求，并针对遗漏边界发起交叉挑刺。</p>
      <p>只有当你确认冻结验收标准，任务才会进入隔离开发，从源头减少返工。</p>
      <p><a href="docs/ARCHITECTURE.md">了解架构与对齐机制 →</a></p>
    </td>
    <td width="54%" valign="middle">
      <img src="docs/assets/v0.6.0/feature-council-theater.png" width="100%" alt="Olympus Council 四方圆桌讨论与交叉挑刺" />
    </td>
  </tr>
  <tr>
    <td width="46%" valign="middle">
      <h3>安静并发，按需下钻的工程驾驶舱</h3>
      <p>多个项目共享同一个 Zeus 主控界面，却在独立工作区与分片状态库中并行推进，彼此不抢锁、不串上下文。</p>
      <p>平时保持克制留白，点开任意任务卡片即可下钻到四列动态执行拓扑，实时查看已完成事实、后续计划与必过验货护栏。</p>
      <p><a href="docs/GUIDE.md">查看多项目并发与技术手册 →</a></p>
    </td>
    <td width="54%" valign="middle">
      <img src="docs/assets/v0.6.0/feature-l2-cockpit.png" width="100%" alt="按需下钻的四列动态执行拓扑与实时任务驾驶舱" />
    </td>
  </tr>
  <tr>
    <td width="46%" valign="middle">
      <h3>冷启动独立验货与零点击交付清单</h3>
      <p>干活的代理不给自己打分：独立验货进程在隔离环境重新启动真实服务与浏览器，逐条核对验收项、隐蔽用例和冷重启持久化。</p>
      <p>通过后直接在对话流里呈现逐条打勾的交付清单与真实截图画廊；连续两轮未过自动止损，交由人类拍板。</p>
      <p><a href="docs/releases/v0.6.0/README.md">查看 v0.6.0 实机验收报告 →</a></p>
    </td>
    <td width="54%" valign="middle">
      <img src="docs/assets/v0.6.0/feature-verify-evidence.png" width="100%" alt="独立验货完整证据包与真实截图画廊" />
    </td>
  </tr>
  <tr>
    <td width="46%" valign="middle">
      <h3>跨轮上下文进化（Nyx 上下文系统）</h3>
      <p>每次通过验货的项目进展与返工中暴露的真实教训，都会自动写入本地可读、可编辑的 Markdown 资产库。</p>
      <p>下一轮开工时系统按上限自动召回相关项目摘要与避坑规则，同类问题在设计阶段就能被拦截。</p>
      <p><a href="docs/releases/v0.6.0/architecture-v06.html">查看 v0.6.0 离线架构全览 →</a></p>
    </td>
    <td width="54%" valign="middle">
      <img src="docs/assets/v0.6.0/feature-nyx-evolve.png" width="100%" alt="Nyx 本地 Markdown 上下文与跨轮经验面板" />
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
| **系统架构与离线交互页** | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · [v0.6.0 架构全览 (HTML)](docs/releases/v0.6.0/architecture-v06.html) · [v0.5 → v0.6 演进对比 (HTML)](docs/releases/v0.6.0/v05-to-v06-evolution.html) · [架构全景图](docs/assets/v0.6.0/architecture-v06-overview.png) |
| **v0.6.0 发布归档与实机压测** | [docs/releases/v0.6.0/README.md](docs/releases/v0.6.0/README.md) · [BlackNote v2 交付实拍](docs/assets/v0.6.0/blacknote-v060-flagship-masonry.png) · [CHANGELOG.md](CHANGELOG.md) |
| **技术手册与 CLI 参考** | [docs/GUIDE.md](docs/GUIDE.md) |
| **界面设计系统与视觉不变量** | [DESIGN.md](DESIGN.md) |
| **开发规范、术语表与协议** | [AGENTS.md](AGENTS.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [GLOSSARY.md](GLOSSARY.md) · MIT [LICENSE](LICENSE) |

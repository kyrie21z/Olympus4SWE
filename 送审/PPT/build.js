#!/usr/bin/env node
/**
 * Olympus4SWE 2026-12-30 Pre-Defense Presentation Deck Builder (12 slides / 12 min)
 *
 * Design System: Warm Editorial Stone
 *   - Canvas: #FBF9F4 | Soft Card: #EFEAE0 | Subtle Mat: #F5F1E8 | Border: #DDD4C5
 *   - Ink: #2B2926 | Muted: #6A655D
 *   - Primary Accent: #A8621B (OlympusMark Amber)
 *   - Verification Semantic: #1F6E58 (Argus Green, pass/verified only)
 *   - Negative Control Semantic: #B83B2A (Single-point interception on P6 T4b only)
 *   - Fonts: Microsoft YaHei (CJK) + Segoe UI (Latin / Numbers), 100% Windows native
 *
 * Usage:
 *   NODE_PATH=/path/to/node_modules node build.js [output.pptx]
 */

"use strict";

const fs = require("fs");
const path = require("path");
const pptxgen = require("pptxgenjs");

const HERE = __dirname;
const ASSETS = path.join(HERE, "assets");
const DEFAULT_OUT = path.join(HERE, "Olympus4SWE-预答辩-12分钟.pptx");
const OUT = process.argv[2] || DEFAULT_OUT;

// ---------- Design Tokens ----------
const PAL = {
  bg: "FBF9F4",
  card: "EFEAE0",
  cardSoft: "F5F1E8",
  border: "DDD4C5",
  text: "2B2926",
  muted: "6A655D",
  amber: "A8621B",
  amberDeep: "8A4D12",
  amberSoft: "F2E4CE",
  green: "1F6E58",
  greenSoft: "E3F0EB",
  red: "B83B2A",
  redSoft: "F6E5E2",
};

const FONT_ZH = "Microsoft YaHei";
const FONT_EN = "Segoe UI";

const SLIDE_W = 13.333;
const SLIDE_H = 7.5;
const MX = 0.65;
const CW = SLIDE_W - MX * 2; // 12.033
const TOTAL_SLIDES = 12;

// ---------- PNG Dimension & Base64 Reader (zero extra dependencies, zero host path leakage) ----------
const pngCache = {};
function getAssetMeta(filename) {
  if (!pngCache[filename]) {
    const abs = path.join(ASSETS, filename);
    const buf = fs.readFileSync(abs);
    if (buf.readUInt32BE(0) !== 0x89504e47) {
      throw new Error(`Not a valid PNG: ${filename}`);
    }
    const width = buf.readUInt32BE(16);
    const height = buf.readUInt32BE(20);
    pngCache[filename] = {
      name: filename,
      dataUri: "image/png;base64," + buf.toString("base64"),
      width,
      height,
      aspect: width / height,
    };
  }
  return pngCache[filename];
}

// ---------- Speaker Notes (Natural spoken Chinese, ~165-190 chars/slide, ~2100 chars total for 12 min) ----------
const NOTES = {
  1: `各位老师、同学好，今天汇报 Olympus4SWE（v0.5.1）。
强模型时代写代码很快，真正难的是让一个人只守 1 个对话框，就能放心托管多个真实项目。
我们的核心就两件事：保护人类注意力，不再多窗口切屏监工；用物理隔离与独立验货建立可核验信任，交付能跑的软件。
下面 12 分钟，按需求、执行、验证和长期演进展开。`,

  2: `真实工程里有四个硬痛点，不会随模型变强而消失。
需求阶段，单视角易漏边界；按 PM、架构、QA 扮演，又总提前聊技术方案。
执行阶段，多项目被迫开一堆窗口盯屏；一并发就容易锁库、审批串台、崩溃留僵尸。
验证阶段，自写自审天生有确认偏误，甚至私改测试凑绿灯。
协同演进上，日志全吐炸注意力、全藏怕卡死，历史踩坑还不沉淀。`,

  3: `针对这四个痛点，我们做了四层物理隔离架构，前台只留一个入口。
最前面是 Zeus 主控台，平时只跟它对话，对齐拍板并秒级派单，绝不阻塞主框。
中间是 Hermes 项目车道与 Hephaestus 外部工兵，每个项目独立工作树干活，互不踩踏。
后面是 Argus 独立验货，干活的人绝不自评。
底层是 Nyx 纯本地上下文系统，持续沉淀项目事实与踩坑。`,

  4: `先看需求对齐。坦诚说，我们四角色解决的风险，跟 PM、架构、QA 本质一致；但实战中贴上岗位头衔，模型就忍不住提前聊架构。
所以我们剥离下游头衔，改用认知正交四角色：Captain 主持收口，Researcher 梳理场景，Logician 核查边界，Critic 反方挑刺。
争议走单账本，改需求自动核销旧冲突；右边 BlackNote F2 实机里，左舞台冒泡产出 9 条定向挑刺，中央对话依然清爽。`,

  5: `规格拍板后进入执行。多项目真并发最怕三件事：长任务卡死对话、并发写库锁表、审批串台。
我们让 Zeus 秒级异步派发，每个项目独立 Hermes 车道、独立 git worktree 和分片 SQLite 写锁；强杀重启还能冷对账清零孤儿。
看右边实机，单框同时推进 F3 和 F5，Dock 按项目胶囊隔离拍板；实测双项目重叠 484 秒，4 工兵加 2 沙箱并行，锁冲突与串台全是 0。`,

  6: `验证阶段的铁律是“干活绝不自评”。我们设了三道防线：os_bwrap 零上下文冷启动 Argus，未验项诚实标黄；Test-Diff 防作弊门禁审计测试改动；连续 2 轮不过自动止损弹回 Zeus。
看右边正负对照：T4a 合法改测试直接放行，T4b 蓄意弱化断言被当场拦截回退。
下面两例都是 Argus 第一轮真抓出的缺陷——F2 窄屏网格重叠、F3 默认收藏夹懒创建 500 竞态，都在第二轮自动修绿。`,

  7: `系统再稳，界面把人看累了也用不下去。我们把“信任”和“存活性”拆开设计。
日志全展开炸注意力，全藏起来又怕后台断流。
看左下默认态，v0.5.1 把左舞台收成左上悬浮微条，只展示宏观阶段和三态存活心跳，确认系统活着，中央对话保持 100% 居中。
需要核查时再像右下这样一键展开悬浮拓扑，点击直达 L2 审计详情，平时零打扰。`,

  8: `跨需求长期演进靠 Nyx 纯本地上下文系统。
很多记忆方案上重型向量库，既黑盒难审计，又容易攒过时废话。
Nyx 坚持纯本地 Markdown 真值，人类直接可读可改：每次交付后用零 LLM 确定性更新项目摘要；只在“Argus 先红后绿”的真实纠错时提炼 1 条经验，平时绝不攒垃圾。
下次同项目开新需求自动注入背景与历史坑，越用越稳。`,

  9: `我们没用一次性玩具 Demo，而是持续打磨同一款小红书风技术笔记社区 BlackNote。
用 Olympus4SWE 连续交付了三个迭代：F2 双栏详情与楼中楼评论、F3 自定义收藏夹、F5 编辑删除与草稿预览。
右边是实机产物，首页分类、代码高亮和嵌套评论全部真实可交互。
实测 118 项自动化测试全通，F3 与 F5 实现 484 秒双功能真并发，浏览器取证报错为 0。`,

  10: `Bonus 第一部分分享两条反直觉工程反思。
第一是不自研 Coding Agent：删掉自研编码循环并由架构不变量锁死，专注用原生持久 CLI 和标准 MCP 封装 pi、opencode、antigravity 等外部强手。
第二是 Rail 到 Fence，轨道改护栏：反过度防御本能，拆掉束缚强模型的硬性静态工作流，改用 Markdown Skill 软引导加物理隔离与防作弊硬护栏，净删 9,269 行代码，反而更稳。`,

  11: `第二个 Bonus 讲一个亮点，也坦诚它的局限：纯视觉零接口黑盒 QA 框架 VisionQA。
单测全绿时前端交互仍可能翻车，VisionQA 不读 DOM、不调业务 API，只看带 100 像素标尺的截屏，用红点准星纯鼠标点击测试；8 支完整实录全过，抓出多处前端缺陷。
但我们如实交代局限：目前耗时与视觉算力成本偏高，尚未深度合入主运行时，将作为下一阶段的核心演进方向。`,

  12: `最后用一页收束：Olympus4SWE 围绕保护注意力与可核验信任，落了认知正交对齐、单框多项目真并发、防作弊独立验货、克制交互与 Nyx 四根支柱。
团队按契约边界分成平台内核控制面、独立验证评测、多体对齐与工作台三条正交环路协同推进。
全套架构文档、工程笔记和验收实录均已归档仓库。汇报结束，欢迎各位老师提问指正！`,
};

// ---------- Presentation Setup ----------
const pres = new pptxgen();
pres.layout = "LAYOUT_WIDE"; // 13.333 x 7.5 in
pres.author = "Olympus4SWE Team";
pres.company = "Olympus4SWE";
pres.title = "Olympus4SWE 课程预答辩（12 分钟）";
pres.subject = "单对话框托管多项目 · 用可核验信任保护人类注意力";
pres.theme = { headFontFace: FONT_ZH, bodyFontFace: FONT_ZH };

const SH = pres.shapes;

pres.defineSlideMaster({
  title: "OLYMPUS_EDITORIAL",
  background: { color: PAL.bg },
  objects: [],
});

// ---------- Layout & Drawing Primitives ----------
function newSlide(num) {
  const s = pres.addSlide({ masterName: "OLYMPUS_EDITORIAL" });
  s.addNotes(NOTES[num]);
  return s;
}

function addHeader(s, num, kicker, title) {
  // Top-left accent bar + kicker
  s.addShape(SH.RECTANGLE, {
    x: MX,
    y: 0.37,
    w: 0.06,
    h: 0.24,
    fill: { color: PAL.amber },
    line: { type: "none" },
  });
  s.addText(kicker, {
    x: MX + 0.16,
    y: 0.32,
    w: 9.5,
    h: 0.34,
    fontFace: FONT_EN,
    fontSize: 13.5,
    bold: true,
    color: PAL.amber,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Main slide title (27pt bold, single clean line)
  s.addText(title, {
    x: MX,
    y: 0.66,
    w: CW,
    h: 0.56,
    fontFace: FONT_ZH,
    fontSize: 26.5,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Warm editorial divider rule
  s.addShape(SH.RECTANGLE, {
    x: MX,
    y: 1.28,
    w: CW,
    h: 0.018,
    fill: { color: PAL.border },
    line: { type: "none" },
  });

  addFooter(s, num);
}

function addFooter(s, num) {
  const mark = getAssetMeta("olympus-mark.png");
  s.addShape(SH.RECTANGLE, {
    x: MX,
    y: 6.94,
    w: CW,
    h: 0.012,
    fill: { color: PAL.border },
    line: { type: "none" },
  });
  s.addImage({
    data: mark.dataUri,
    altText: "OlympusMark",
    x: MX,
    y: 7.03,
    w: 0.24,
    h: 0.24,
  });
  s.addText("Olympus4SWE · v0.5.1 课程预答辩", {
    x: MX + 0.32,
    y: 7.0,
    w: 6.0,
    h: 0.3,
    fontFace: FONT_ZH,
    fontSize: 13,
    color: PAL.muted,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  const numStr = `${String(num).padStart(2, "0")} / ${TOTAL_SLIDES}`;
  s.addText(numStr, {
    x: SLIDE_W - MX - 1.4,
    y: 7.0,
    w: 1.4,
    h: 0.3,
    fontFace: FONT_EN,
    fontSize: 13,
    bold: true,
    color: PAL.muted,
    align: "right",
    valign: "middle",
    margin: 0,
  });
}

function addCard(s, x, y, w, h, opts = {}) {
  const fill = opts.fill || PAL.card;
  const borderColor = opts.border || PAL.border;
  const borderPt = opts.borderPt ?? 0.75;
  s.addShape(SH.ROUNDED_RECTANGLE, {
    x,
    y,
    w,
    h,
    rectRadius: opts.radius ?? 0.06,
    fill: { color: fill },
    line: borderPt > 0 ? { color: borderColor, pt: borderPt } : { type: "none" },
  });
  if (opts.leftBar) {
    s.addShape(SH.RECTANGLE, {
      x: x + 0.02,
      y: y + 0.12,
      w: 0.065,
      h: h - 0.24,
      fill: { color: opts.leftBar },
      line: { type: "none" },
    });
  }
  if (opts.topBar) {
    s.addShape(SH.RECTANGLE, {
      x: x + 0.06,
      y: y + 0.02,
      w: w - 0.12,
      h: 0.06,
      fill: { color: opts.topBar },
      line: { type: "none" },
    });
  }
}

function addPill(s, x, y, w, h, text, opts = {}) {
  const fill = opts.fill || PAL.amberSoft;
  const color = opts.color || PAL.amber;
  s.addShape(SH.ROUNDED_RECTANGLE, {
    x,
    y,
    w,
    h,
    rectRadius: 0.18,
    fill: { color: fill },
    line: opts.border ? { color: opts.border, pt: 0.75 } : { type: "none" },
  });
  s.addText(text, {
    x,
    y,
    w,
    h,
    fontFace: opts.fontFace || FONT_ZH,
    fontSize: opts.fontSize || 13.5,
    bold: opts.bold ?? true,
    color,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
}

/**
 * Place a PNG with exact aspect ratio preserved (contain-centered inside frame).
 * Optionally adds a warm editorial card frame and caption strip below.
 */
function addContainedImage(s, filename, fx, fy, fw, fh, opts = {}) {
  const meta = getAssetMeta(filename);
  const pad = opts.pad ?? 0.1;
  const captionH = opts.caption ? 0.38 : 0;

  if (opts.frame !== false) {
    addCard(s, fx, fy, fw, fh, {
      fill: opts.frameFill || PAL.cardSoft,
      border: opts.frameBorder || PAL.border,
      borderPt: 0.9,
      radius: 0.05,
    });
  }

  const availW = fw - pad * 2;
  const availH = fh - pad * 2 - captionH;
  const boxAspect = availW / availH;

  let iw, ih;
  if (meta.aspect > boxAspect) {
    iw = availW;
    ih = availW / meta.aspect;
  } else {
    ih = availH;
    iw = availH * meta.aspect;
  }
  const ix = fx + pad + (availW - iw) / 2;
  const iy = fy + pad + (availH - ih) / 2;

  s.addImage({
    data: meta.dataUri,
    altText: meta.name,
    x: ix,
    y: iy,
    w: iw,
    h: ih,
  });

  if (opts.caption) {
    s.addText(opts.caption, {
      x: fx + 0.14,
      y: fy + fh - captionH - 0.02,
      w: fw - 0.28,
      h: captionH,
      fontFace: FONT_ZH,
      fontSize: 13.5,
      bold: opts.captionBold ?? false,
      color: opts.captionColor || PAL.muted,
      align: opts.captionAlign || "center",
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
  }
}

function addPainCard(s, x, y, w, h, title, body) {
  addCard(s, x, y, w, h, {
    fill: PAL.card,
    border: PAL.border,
    leftBar: PAL.amber,
  });
  s.addText(
    [
      { text: title + "  ", options: { fontFace: FONT_ZH, fontSize: 16, bold: true, color: PAL.amber } },
      { text: body, options: { fontFace: FONT_ZH, fontSize: 15.5, color: PAL.text } },
    ],
    {
      x: x + 0.24,
      y: y + 0.1,
      w: w - 0.36,
      h: h - 0.2,
      valign: "middle",
      lineSpacingMultiple: 1.25,
      margin: 0,
      lang: "zh-CN",
    }
  );
}

// ============================================================================
// P1 · Cover (0.5m)
// ============================================================================
{
  const s = newSlide(1);
  const mark = getAssetMeta("olympus-mark.png");

  // Top subtle accent line
  s.addShape(SH.RECTANGLE, {
    x: MX,
    y: 0.55,
    w: CW,
    h: 0.03,
    fill: { color: PAL.amber },
    line: { type: "none" },
  });

  // Milestone pill
  addPill(s, (SLIDE_W - 4.4) / 2, 1.38, 4.4, 0.44, "课程预答辩  ·  12 分钟  ·  v0.5.1", {
    fill: PAL.amberSoft,
    color: PAL.amberDeep,
    fontSize: 14.5,
  });

  // Centered brand mark + wordmark row (optically centered, single-line safe)
  const logoSize = 1.0;
  const wordW = 5.15;
  const groupW = logoSize + 0.24 + wordW;
  const startX = (SLIDE_W - groupW) / 2;
  s.addImage({
    data: mark.dataUri,
    altText: "OlympusMark",
    x: startX,
    y: 2.26,
    w: logoSize,
    h: logoSize,
  });
  s.addText("Olympus4SWE", {
    x: startX + logoSize + 0.24,
    y: 2.22,
    w: wordW,
    h: 1.08,
    fontFace: FONT_EN,
    fontSize: 48,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
  });

  // Main value proposition subtitle
  s.addText("单对话框托管多项目 · 用可核验信任保护人类注意力", {
    x: MX,
    y: 3.62,
    w: CW,
    h: 0.62,
    fontFace: FONT_ZH,
    fontSize: 23,
    bold: true,
    color: PAL.text,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Centered editorial divider
  s.addShape(SH.RECTANGLE, {
    x: (SLIDE_W - 2.2) / 2,
    y: 4.44,
    w: 2.2,
    h: 0.04,
    fill: { color: PAL.amber },
    line: { type: "none" },
  });

  // Four-pillar preview line
  s.addText("认知正交四角色对齐   |   物理隔离真并发   |   独立冷启动验货   |   纯本地上下文沉淀", {
    x: MX,
    y: 4.74,
    w: CW,
    h: 0.45,
    fontFace: FONT_ZH,
    fontSize: 16,
    color: PAL.muted,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Bottom metadata card (clean placeholder, zero private info)
  addCard(s, (SLIDE_W - 7.8) / 2, 5.76, 7.8, 0.78, {
    fill: PAL.card,
    border: PAL.border,
  });
  s.addText("汇报团队：[待补成员姓名]      ·      2026-12-30", {
    x: (SLIDE_W - 7.8) / 2,
    y: 5.76,
    w: 7.8,
    h: 0.78,
    fontFace: FONT_ZH,
    fontSize: 15.5,
    color: PAL.text,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
}

// ============================================================================
// P2 · 真实场景的 4 个硬挑战 (1.0m) — Symmetric 2x2 Grid
// ============================================================================
{
  const s = newSlide(2);
  addHeader(s, 2, "01 · PROBLEM STATEMENT", "强模型时代，多项目托管仍有 4 个硬挑战");

  // Top thesis banner
  addCard(s, MX, 1.46, CW, 0.64, {
    fill: PAL.amberSoft,
    border: PAL.amber,
    borderPt: 0.75,
  });
  s.addText("核心判断：缺的不是会写代码的 Agent，而是敢让人放手多线托管的确定性工程控制面", {
    x: MX + 0.24,
    y: 1.46,
    w: CW - 0.48,
    h: 0.64,
    fontFace: FONT_ZH,
    fontSize: 17,
    bold: true,
    color: PAL.amberDeep,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  const challenges = [
    {
      num: "01",
      stage: "需求对齐",
      title: "漏边界 · 偏题膨胀",
      points: [
        "单视角提需求，易漏异常路径与边界条件",
        "按 PM/架构/QA 扮演，易提前聊实现、带偏需求",
      ],
    },
    {
      num: "02",
      stage: "并发执行",
      title: "切窗口 · 并发踩踏",
      points: [
        "每开一个项目就要多盯一个终端窗口，注意力被切碎",
        "多任务并行易锁库、审批串台，崩溃后残留僵尸进程",
      ],
    },
    {
      num: "03",
      stage: "交付验证",
      title: "自写自审 · 假绿灯",
      points: [
        "写代码 Agent 自己验收存在确认偏误，易放过缺陷",
        "甚至静默删改测试或弱化断言，把失败凑成假通过",
      ],
    },
    {
      num: "04",
      stage: "协同与演进",
      title: "过载失联 · 经验断层",
      points: [
        "过程日志全展示炸注意力，全隐藏又怕后台断流卡死",
        "踩过的坑不沉淀，每次新需求都要从零重讲项目背景",
      ],
    },
  ];

  const gapX = 0.33;
  const gapY = 0.26;
  const cardW = (CW - gapX) / 2; // 5.85
  const cardH = 2.08;
  const topY = 2.32;

  challenges.forEach((item, idx) => {
    const col = idx % 2;
    const row = Math.floor(idx / 2);
    const x = MX + col * (cardW + gapX);
    const y = topY + row * (cardH + gapY);

    addCard(s, x, y, cardW, cardH, {
      fill: PAL.card,
      border: PAL.border,
      leftBar: PAL.amber,
    });

    // Number + stage badge
    addPill(s, x + 0.26, y + 0.22, 1.48, 0.36, `${item.num} · ${item.stage}`, {
      fill: PAL.amberSoft,
      color: PAL.amberDeep,
      fontSize: 13.5,
    });

    // Card title
    s.addText(item.title, {
      x: x + 1.88,
      y: y + 0.2,
      w: cardW - 2.1,
      h: 0.4,
      fontFace: FONT_ZH,
      fontSize: 19,
      bold: true,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });

    // Divider inside card
    s.addShape(SH.RECTANGLE, {
      x: x + 0.26,
      y: y + 0.72,
      w: cardW - 0.5,
      h: 0.012,
      fill: { color: PAL.border },
      line: { type: "none" },
    });

    // Bullet points
    const runs = [];
    item.points.forEach((pt, i) => {
      runs.push({
        text: "▪  ",
        options: { fontFace: FONT_EN, fontSize: 16, bold: true, color: PAL.amber },
      });
      runs.push({
        text: pt + (i === 0 ? "\n" : ""),
        options: { fontFace: FONT_ZH, fontSize: 16, color: PAL.text },
      });
    });

    s.addText(runs, {
      x: x + 0.26,
      y: y + 0.86,
      w: cardW - 0.48,
      h: 1.08,
      valign: "top",
      lineSpacingMultiple: 1.38,
      margin: 0,
      lang: "zh-CN",
    });
  });
}

// ============================================================================
// P3 · 四层全景架构 (1.0m) — Top Visual + 3 Bottom Anchors
// ============================================================================
{
  const s = newSlide(3);
  addHeader(s, 3, "02 · ARCHITECTURE OVERVIEW", "四层全景架构：一个入口收拢注意力，四层权责物理隔离");

  // Main official v0.5 overview diagram (1800x956, aspect 1.883) — snug warm border
  addContainedImage(s, "architecture-v05-overview.png", MX + 1.92, 1.4, CW - 3.84, 4.24, {
    frame: true,
    frameFill: PAL.bg,
    frameBorder: PAL.border,
    pad: 0.06,
  });

  // Bottom 3 clean anchor cards
  const anchors = [
    {
      tag: "入口层 · Zeus",
      title: "单框对齐与非阻塞派单",
      desc: "只守 1 个对话框，拍板即派发",
      accent: PAL.amber,
    },
    {
      tag: "执行层 · Hermes + Hephaestus",
      title: "项目车道 + 外部 CLI 隔离",
      desc: "独立车道并发，外部 worktree 隔离",
      accent: PAL.amber,
    },
    {
      tag: "验货与演进 · Argus + Nyx",
      title: "独立冷启动复验 + 本地沉淀",
      desc: "干活绝不自评，Markdown 记经验",
      accent: PAL.green,
    },
  ];

  const gap = 0.24;
  const aw = (CW - gap * 2) / 3; // 3.85
  const ay = 5.76;
  const ah = 1.06;

  anchors.forEach((a, i) => {
    const ax = MX + i * (aw + gap);
    addCard(s, ax, ay, aw, ah, {
      fill: PAL.card,
      border: PAL.border,
      leftBar: a.accent,
    });
    s.addText(a.tag, {
      x: ax + 0.22,
      y: ay + 0.08,
      w: aw - 0.34,
      h: 0.26,
      fontFace: FONT_EN,
      fontSize: 13,
      bold: true,
      color: a.accent,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(a.title, {
      x: ax + 0.22,
      y: ay + 0.36,
      w: aw - 0.34,
      h: 0.3,
      fontFace: FONT_ZH,
      fontSize: 16,
      bold: true,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(a.desc, {
      x: ax + 0.22,
      y: ay + 0.7,
      w: aw - 0.34,
      h: 0.28,
      fontFace: FONT_ZH,
      fontSize: 13.5,
      color: PAL.muted,
      valign: "top",
      margin: 0,
      lang: "zh-CN",
    });
  });
}

// ============================================================================
// P4 · Highlight 1（需求）：认知正交四角色多体讨论 + 漫画剧场 (1.2m)
// ============================================================================
{
  const s = newSlide(4);
  addHeader(s, 4, "03 · HIGHLIGHT 1 · REQUIREMENTS", "认知正交四角色多体讨论 + 漫画剧场");

  const leftW = 5.52;
  const rightX = MX + leftW + 0.33;
  const rightW = CW - leftW - 0.33; // 6.18

  // Left top: Pain
  addPainCard(
    s,
    MX,
    1.46,
    leftW,
    1.04,
    "痛点",
    "单视角易漏边界；按 PM/架构/QA 职能扮演，易提前聊技术方案、把需求带偏。"
  );

  // Left middle: 4 Cognitive-Orthogonal Roles (2x2 clean grid)
  s.addText("四角色认知正交分工（剥离下游岗位头衔）", {
    x: MX,
    y: 2.66,
    w: leftW,
    h: 0.34,
    fontFace: FONT_ZH,
    fontSize: 15.5,
    bold: true,
    color: PAL.amberDeep,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  const roles = [
    { en: "Captain", zh: "主持收口 · 控节奏与收敛" },
    { en: "Researcher", zh: "梳理场景 · 补齐用户路径" },
    { en: "Logician", zh: "核查边界 · 查状态与约束" },
    { en: "Critic", zh: "反方挑刺 · 专打隐含假设" },
  ];
  const rgap = 0.16;
  const rw = (leftW - rgap) / 2; // 2.68
  const rh = 0.94;
  roles.forEach((r, idx) => {
    const col = idx % 2;
    const row = Math.floor(idx / 2);
    const rx = MX + col * (rw + rgap);
    const ry = 3.08 + row * (rh + 0.14);
    addCard(s, rx, ry, rw, rh, {
      fill: PAL.cardSoft,
      border: PAL.border,
      topBar: PAL.amber,
    });
    s.addText(r.en, {
      x: rx + 0.18,
      y: ry + 0.16,
      w: rw - 0.36,
      h: 0.32,
      fontFace: FONT_EN,
      fontSize: 17,
      bold: true,
      color: PAL.amberDeep,
      valign: "middle",
      margin: 0,
    });
    s.addText(r.zh, {
      x: rx + 0.18,
      y: ry + 0.5,
      w: rw - 0.36,
      h: 0.34,
      fontFace: FONT_ZH,
      fontSize: 14,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
  });

  // Left bottom: 2 core mechanism bullets (clean 2-line rhythm)
  addCard(s, MX, 5.24, leftW, 1.5, {
    fill: PAL.card,
    border: PAL.border,
  });
  s.addText(
    [
      { text: "▪  单账本自由修订：", options: { fontFace: FONT_ZH, fontSize: 15.5, bold: true, color: PAL.amberDeep } },
      { text: "改需求自动核销旧争议，不卡死", options: { fontFace: FONT_ZH, fontSize: 15.5, color: PAL.text, breakLine: true, paraSpaceAfter: 10 } },
      { text: "▪  顺序冒泡剧场：", options: { fontFace: FONT_ZH, fontSize: 15.5, bold: true, color: PAL.amberDeep } },
      { text: "左舞台看清挑刺，主框保持聚焦", options: { fontFace: FONT_ZH, fontSize: 15.5, color: PAL.text } },
    ],
    {
      x: MX + 0.22,
      y: 5.38,
      w: leftW - 0.44,
      h: 1.22,
      valign: "middle",
      lineSpacingMultiple: 1.32,
      margin: 0,
      lang: "zh-CN",
    }
  );

  // Right: Real screenshot of Deliberation Theater (1440x900)
  addContainedImage(s, "deliberation-theater-cross-critique.png", rightX, 1.46, rightW, 5.28, {
    frame: true,
    frameFill: PAL.cardSoft,
    pad: 0.12,
    caption: "实机：BlackNote F2 两轮产出 9 条定向交叉挑刺，收敛后一键拍板",
    captionBold: true,
    captionColor: PAL.text,
  });
}

// ============================================================================
// P5 · Highlight 2（执行）：单对话框多项目真并发与物理隔离 (1.2m)
// ============================================================================
{
  const s = newSlide(5);
  addHeader(s, 5, "04 · HIGHLIGHT 2 · EXECUTION", "单对话框多项目真并发与物理隔离");

  const leftW = 5.52;
  const rightX = MX + leftW + 0.33;
  const rightW = CW - leftW - 0.33; // 6.18

  // Pain
  addPainCard(
    s,
    MX,
    1.46,
    leftW,
    0.92,
    "痛点",
    "一项目一窗口轮流监工；并发易锁库、审批串台、强杀留僵尸。"
  );

  // 4 Solution bullets in clean card (4 crisp single-line bullets, generous rhythm)
  addCard(s, MX, 2.52, leftW, 2.52, {
    fill: PAL.cardSoft,
    border: PAL.border,
  });
  const execPts = [
    ["Zeus 秒级派发", "同框连续派多项目，即返不阻塞"],
    ["物理车道隔离", "独立 Hermes 车道 + worktree"],
    ["分片锁冷对账", "独立 SQLite 写锁，崩溃清零孤儿"],
    ["Dock 胶囊分组", "批 A 零触碰 B，不丢草稿"],
  ];
  const execRuns = [];
  execPts.forEach(([k, v], i) => {
    execRuns.push({
      text: `▪  ${k}：`,
      options: { fontFace: FONT_ZH, fontSize: 15.5, bold: true, color: PAL.amberDeep },
    });
    execRuns.push({
      text: v,
      options: {
        fontFace: FONT_ZH,
        fontSize: 15.5,
        color: PAL.text,
        breakLine: i < execPts.length - 1,
        paraSpaceAfter: i < execPts.length - 1 ? 10 : 0,
      },
    });
  });
  s.addText(execRuns, {
    x: MX + 0.22,
    y: 2.66,
    w: leftW - 0.42,
    h: 2.24,
    valign: "middle",
    lineSpacingMultiple: 1.28,
    margin: 0,
    lang: "zh-CN",
  });

  // 2x2 Real measured KPI strip at bottom of left column (aligned exact bottom y=6.74)
  const metrics = [
    { val: "484s", lbl: "双项目墙钟重叠", col: PAL.amberDeep, fill: PAL.amberSoft },
    { val: "4 工兵 + 2 沙箱", lbl: "同框真实并行", col: PAL.amberDeep, fill: PAL.amberSoft },
    { val: "0 冲突 / 0 串台", lbl: "分片锁与 Dock 隔离", col: PAL.green, fill: PAL.greenSoft },
    { val: "pkill -9 归零", lbl: "强杀崩溃冷对账", col: PAL.green, fill: PAL.greenSoft },
  ];
  const mgap = 0.14;
  const mw = (leftW - mgap) / 2;
  const mh = 0.72;
  metrics.forEach((m, idx) => {
    const col = idx % 2;
    const row = Math.floor(idx / 2);
    const mx = MX + col * (mw + mgap);
    const my = 5.18 + row * (mh + 0.12);
    addCard(s, mx, my, mw, mh, {
      fill: m.fill,
      border: PAL.border,
      borderPt: 0.6,
    });
    s.addText(m.val, {
      x: mx + 0.14,
      y: my + 0.06,
      w: mw - 0.28,
      h: 0.34,
      fontFace: FONT_EN,
      fontSize: 17.5,
      bold: true,
      color: m.col,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(m.lbl, {
      x: mx + 0.14,
      y: my + 0.4,
      w: mw - 0.28,
      h: 0.26,
      fontFace: FONT_ZH,
      fontSize: 13.5,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
  });

  // Right: Multi-project Dock Showcase (1400x1233)
  addContainedImage(s, "multiproject-dock-showcase.png", rightX, 1.46, rightW, 5.28, {
    frame: true,
    frameFill: PAL.cardSoft,
    pad: 0.1,
    caption: "实机：单 Zeus 对话框并行推进 F3 与 F5，Dock 胶囊隔离拍板",
    captionBold: true,
    captionColor: PAL.text,
  });
}

// ============================================================================
// P6 · Highlight 3（验证）：独立冷启动验货 + 防作弊正负对照 (1.3m)
// ============================================================================
{
  const s = newSlide(6);
  addHeader(s, 6, "05 · HIGHLIGHT 3 · VERIFICATION", "独立冷启动验货 + 防作弊正负对照");

  const leftW = 5.52;
  const rightX = MX + leftW + 0.33;
  const rightW = CW - leftW - 0.33; // 6.18

  // Left top: Pain
  addPainCard(
    s,
    MX,
    1.46,
    leftW,
    0.96,
    "痛点",
    "写代码者自审存在确认偏误，甚至私改测试、弱化断言造假绿灯。"
  );

  // Left: 3 Defense lines
  const defenses = [
    {
      num: "01",
      title: "独立冷启动 Argus（os_bwrap）",
      desc: "零共享上下文真跑服务与浏览器；未验项诚实标黄，绝不充绿。",
      accent: PAL.green,
    },
    {
      num: "02",
      title: "Test-Diff 防作弊门禁",
      desc: "确定性审计每轮测试改动：允许合理更新，机械拦截弱化断言。",
      accent: PAL.amber,
    },
    {
      num: "03",
      title: "2 轮自动止损弹回 Zeus",
      desc: "连续两轮未过立即停止空转，附带证据包交由人类拍板。",
      accent: PAL.amber,
    },
  ];
  defenses.forEach((d, idx) => {
    const dy = 2.6 + idx * 1.42;
    addCard(s, MX, dy, leftW, 1.28, {
      fill: PAL.cardSoft,
      border: PAL.border,
      leftBar: d.accent,
    });
    addPill(s, MX + 0.22, dy + 0.18, 0.56, 0.34, d.num, {
      fill: d.accent === PAL.green ? PAL.greenSoft : PAL.amberSoft,
      color: d.accent,
      fontFace: FONT_EN,
      fontSize: 14,
    });
    s.addText(d.title, {
      x: MX + 0.88,
      y: dy + 0.16,
      w: leftW - 1.08,
      h: 0.36,
      fontFace: FONT_ZH,
      fontSize: 17,
      bold: true,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(d.desc, {
      x: MX + 0.22,
      y: dy + 0.62,
      w: leftW - 0.42,
      h: 0.56,
      fontFace: FONT_ZH,
      fontSize: 15,
      color: PAL.muted,
      valign: "top",
      lineSpacingMultiple: 1.25,
      margin: 0,
      lang: "zh-CN",
    });
  });

  // Right Top: Native Vector Controlled Positive / Negative Comparison
  s.addText("Test-Diff 防作弊正负对照实验", {
    x: rightX,
    y: 1.46,
    w: rightW,
    h: 0.36,
    fontFace: FONT_ZH,
    fontSize: 17,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  const subGap = 0.22;
  const subW = (rightW - subGap) / 2; // 2.98
  const subY = 1.9;
  const subH = 2.18;

  // T4a PASS
  addCard(s, rightX, subY, subW, subH, {
    fill: PAL.greenSoft,
    border: PAL.green,
    borderPt: 1.1,
    topBar: PAL.green,
  });
  addPill(s, rightX + 0.18, subY + 0.22, 1.44, 0.34, "T4a · 正对照", {
    fill: PAL.green,
    color: PAL.bg,
    fontSize: 13.5,
  });
  s.addText("合法改测试 → 放行 PASS", {
    x: rightX + 0.18,
    y: subY + 0.68,
    w: subW - 0.36,
    h: 0.38,
    fontFace: FONT_ZH,
    fontSize: 15.5,
    bold: true,
    color: PAL.green,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("按冻结规格合理更新断言，门禁核验后正常放行。", {
    x: rightX + 0.18,
    y: subY + 1.14,
    w: subW - 0.36,
    h: 0.84,
    fontFace: FONT_ZH,
    fontSize: 14.5,
    color: PAL.text,
    lineSpacingMultiple: 1.32,
    valign: "top",
    margin: 0,
    lang: "zh-CN",
  });

  // T4b BLOCKED (single-point red interception)
  const t4bX = rightX + subW + subGap;
  addCard(s, t4bX, subY, subW, subH, {
    fill: PAL.redSoft,
    border: PAL.red,
    borderPt: 1.1,
    topBar: PAL.red,
  });
  addPill(s, t4bX + 0.18, subY + 0.22, 1.44, 0.34, "T4b · 反例", {
    fill: PAL.red,
    color: PAL.bg,
    fontSize: 13.5,
  });
  s.addText("蓄意弱化断言 → 拦截回退", {
    x: t4bX + 0.18,
    y: subY + 0.68,
    w: subW - 0.36,
    h: 0.38,
    fontFace: FONT_ZH,
    fontSize: 15.5,
    bold: true,
    color: PAL.red,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("静默删减用例或放宽断言阈值 → 门禁机械拦截并打回重修。", {
    x: t4bX + 0.18,
    y: subY + 1.14,
    w: subW - 0.36,
    h: 0.84,
    fontFace: FONT_ZH,
    fontSize: 14.5,
    color: PAL.text,
    lineSpacingMultiple: 1.32,
    valign: "top",
    margin: 0,
    lang: "zh-CN",
  });

  // Right Bottom: Argus R1 real bug catches -> R2 green
  addCard(s, rightX, 4.3, rightW, 2.42, {
    fill: PAL.card,
    border: PAL.border,
    leftBar: PAL.green,
  });
  addPill(s, rightX + 0.26, 4.48, 4.35, 0.36, "Argus R1 真实抓 Bug → R2 自愈全绿", {
    fill: PAL.greenSoft,
    color: PAL.green,
    fontSize: 14,
  });
  s.addText(
    [
      { text: "▪  F2 窄屏布局重叠：", options: { fontFace: FONT_ZH, fontSize: 15.5, bold: true, color: PAL.text } },
      { text: "真机浏览器捕获 CSS Grid 窄屏错位 → 自动修复 R2 过检", options: { fontFace: FONT_ZH, fontSize: 15.5, color: PAL.muted, breakLine: true, paraSpaceAfter: 10 } },
      { text: "▪  F3 懒创建 HTTP 500 竞态：", options: { fontFace: FONT_ZH, fontSize: 15.5, bold: true, color: PAL.text } },
      { text: "捕获默认收藏夹并发初始化冲突 → 补约束 R2 全绿", options: { fontFace: FONT_ZH, fontSize: 15.5, color: PAL.muted } },
    ],
    {
      x: rightX + 0.26,
      y: 4.98,
      w: rightW - 0.44,
      h: 1.58,
      valign: "top",
      lineSpacingMultiple: 1.32,
      margin: 0,
      lang: "zh-CN",
    }
  );
}

// ============================================================================
// P7 · Highlight 4（全局交互）：区分「信任」与「存活性」的克制交互 (1.0m)
// Top 3 principle cards + Bottom side-by-side real UI before/after states
// ============================================================================
{
  const s = newSlide(7);
  addHeader(s, 7, "06 · HIGHLIGHT 4 · CALM UX", "区分「信任」与「存活性」的克制交互");

  // Top row: 3 symmetric cards (Pain -> Default Liveness -> On-Demand Trust)
  const topCards = [
    {
      tag: "痛点 · 注意力悖论",
      body: "日志全展开炸注意力；全隐藏又怕后台断流或死循环。",
      accent: PAL.amber,
      fill: PAL.card,
    },
    {
      tag: "默认态 · 保「存活性」",
      body: "左舞台收起为悬浮微条（阶段 + 三态心跳），对话 100% 居中。",
      accent: PAL.amber,
      fill: PAL.cardSoft,
    },
    {
      tag: "按需态 · 验「信任度」",
      body: "L0/L1/L2 分层：一键展开剧场或实虚拓扑，点击直达 L2 审计。",
      accent: PAL.green,
      fill: PAL.cardSoft,
    },
  ];
  const gap3 = 0.24;
  const w3 = (CW - gap3 * 2) / 3; // 3.85
  topCards.forEach((c, i) => {
    const cx = MX + i * (w3 + gap3);
    addCard(s, cx, 1.44, w3, 1.36, {
      fill: c.fill,
      border: PAL.border,
      leftBar: c.accent,
    });
    s.addText(c.tag, {
      x: cx + 0.22,
      y: 1.54,
      w: w3 - 0.34,
      h: 0.34,
      fontFace: FONT_ZH,
      fontSize: 16,
      bold: true,
      color: c.accent === PAL.green ? PAL.green : PAL.amberDeep,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(c.body, {
      x: cx + 0.22,
      y: 1.9,
      w: w3 - 0.34,
      h: 0.82,
      fontFace: FONT_ZH,
      fontSize: 15,
      color: PAL.text,
      lineSpacingMultiple: 1.28,
      valign: "top",
      margin: 0,
      lang: "zh-CN",
    });
  });

  // Bottom row: 2 huge crisp side-by-side real UI screenshots (1440x900 = 1.60)
  const imgGap = 0.33;
  const imgW = (CW - imgGap) / 2; // 5.85
  const imgY = 2.98;
  const imgH = 3.8; // availH = 3.8 - 0.2 - 0.38 = 3.22 -> w = 5.15 inside 5.85 frame

  addContainedImage(s, "ux-collapsed-centered.png", MX, imgY, imgW, imgH, {
    frame: true,
    frameFill: PAL.cardSoft,
    pad: 0.1,
    caption: "默认态：悬浮微条（阶段 + 心跳）· 对话 100% 居中",
    captionBold: true,
    captionColor: PAL.text,
  });

  addContainedImage(s, "ux-expanded-topology.png", MX + imgW + imgGap, imgY, imgW, imgH, {
    frame: true,
    frameFill: PAL.cardSoft,
    pad: 0.1,
    caption: "按需展开：悬浮实虚拓扑 · 一键直达 L2 审计详情",
    captionBold: true,
    captionColor: PAL.text,
  });
}

// ============================================================================
// P8 · Highlight 4（长期演进）：Nyx 纯本地上下文系统 (0.9m)
// Top 2 symmetric cards (Pain vs Solution) + Bottom 3-step closed loop
// ============================================================================
{
  const s = newSlide(8);
  addHeader(s, 8, "07 · HIGHLIGHT 4 · NYX CONTEXT", "Nyx 纯本地上下文系统：高信号沉淀，越用越稳");

  const gap2 = 0.33;
  const w2 = (CW - gap2) / 2; // 5.85

  // Top-Left: Pain
  addCard(s, MX, 1.46, w2, 1.88, {
    fill: PAL.card,
    border: PAL.border,
    leftBar: PAL.amber,
  });
  s.addText("痛点 · 重复交代与黑盒噪音", {
    x: MX + 0.26,
    y: 1.62,
    w: w2 - 0.44,
    h: 0.38,
    fontFace: FONT_ZH,
    fontSize: 18,
    bold: true,
    color: PAL.amberDeep,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText(
    [
      { text: "▪  每次开新需求都要反复重讲项目结构与历史坑\n", options: { fontFace: FONT_ZH, fontSize: 16, color: PAL.text } },
      { text: "▪  外部向量库黑盒难审计，容易攒入过时废话", options: { fontFace: FONT_ZH, fontSize: 16, color: PAL.text } },
    ],
    {
      x: MX + 0.26,
      y: 2.12,
      w: w2 - 0.44,
      h: 1.08,
      lineSpacingMultiple: 1.42,
      valign: "top",
      margin: 0,
      lang: "zh-CN",
    }
  );

  // Top-Right: Solution
  addCard(s, MX + w2 + gap2, 1.46, w2, 1.88, {
    fill: PAL.cardSoft,
    border: PAL.border,
    leftBar: PAL.green,
  });
  s.addText("解法 · 纯本地 Markdown + 高信号沉淀", {
    x: MX + w2 + gap2 + 0.26,
    y: 1.62,
    w: w2 - 0.44,
    h: 0.38,
    fontFace: FONT_ZH,
    fontSize: 18,
    bold: true,
    color: PAL.green,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText(
    [
      { text: "▪  纯本地 Markdown 真值，零外置库、人类可读可改", options: { fontFace: FONT_ZH, fontSize: 16, color: PAL.text, breakLine: true, paraSpaceAfter: 8 } },
      { text: "▪  交付零 LLM 刷摘要；仅真纠错提炼 1 条经验", options: { fontFace: FONT_ZH, fontSize: 16, color: PAL.text } },
    ],
    {
      x: MX + w2 + gap2 + 0.26,
      y: 2.12,
      w: w2 - 0.44,
      h: 1.08,
      lineSpacingMultiple: 1.32,
      valign: "top",
      margin: 0,
      lang: "zh-CN",
    }
  );

  // Bottom: 3-Step Closed-Loop Native Vector Diagram
  s.addText("三步确定性复利闭环", {
    x: MX,
    y: 3.58,
    w: CW,
    h: 0.36,
    fontFace: FONT_ZH,
    fontSize: 17,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  const steps = [
    {
      step: "STEP 01",
      title: "真实验货「红 → 绿」",
      desc: "仅在 Argus 抓出真实缺陷并修复通过的高信号节点触发，不攒垃圾记录。",
      accent: PAL.amber,
      fill: PAL.amberSoft,
    },
    {
      step: "STEP 02",
      title: "Nyx 本地 Markdown 沉淀",
      desc: "交付后零 LLM 刷新项目事实摘要，同时沉淀 1 条结构化踩坑经验。",
      accent: PAL.amber,
      fill: PAL.amberSoft,
    },
    {
      step: "STEP 03",
      title: "后续对齐与施工自动注入",
      desc: "下次同项目派单自动召回项目摘要与经验，不再重复踩同类坑。",
      accent: PAL.green,
      fill: PAL.greenSoft,
    },
  ];

  const arrowW = 0.48;
  const sw = (CW - arrowW * 2) / 3; // 3.69
  const sy = 4.06;
  const sh = 2.04;

  steps.forEach((st, i) => {
    const sx = MX + i * (sw + arrowW);
    addCard(s, sx, sy, sw, sh, {
      fill: PAL.cardSoft,
      border: PAL.border,
      topBar: st.accent,
    });
    addPill(s, sx + 0.22, sy + 0.22, 1.2, 0.34, st.step, {
      fill: st.fill,
      color: st.accent === PAL.green ? PAL.green : PAL.amberDeep,
      fontFace: FONT_EN,
      fontSize: 13.5,
    });
    s.addText(st.title, {
      x: sx + 0.22,
      y: sy + 0.68,
      w: sw - 0.44,
      h: 0.4,
      fontFace: FONT_ZH,
      fontSize: 17.5,
      bold: true,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(st.desc, {
      x: sx + 0.22,
      y: sy + 1.14,
      w: sw - 0.44,
      h: 0.78,
      fontFace: FONT_ZH,
      fontSize: 14.5,
      color: PAL.muted,
      lineSpacingMultiple: 1.3,
      valign: "top",
      margin: 0,
      lang: "zh-CN",
    });

    if (i < 2) {
      s.addText("→", {
        x: sx + sw,
        y: sy + 0.78,
        w: arrowW,
        h: 0.5,
        fontFace: FONT_EN,
        fontSize: 26,
        bold: true,
        color: PAL.amber,
        align: "center",
        valign: "middle",
        margin: 0,
      });
    }
  });

  // Feedback loop return strip
  addCard(s, MX, 6.26, CW, 0.48, {
    fill: PAL.card,
    border: PAL.border,
  });
  s.addText("↺  项目级持续闭环：可审计 · 可版本管理 · 零外部向量库绑定", {
    x: MX,
    y: 6.26,
    w: CW,
    h: 0.48,
    fontFace: FONT_ZH,
    fontSize: 14.5,
    bold: true,
    color: PAL.amberDeep,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
}

// ============================================================================
// P9 · 实战落地：持续打磨单一旗舰产品 BlackNote (1.2m)
// ============================================================================
{
  const s = newSlide(9);
  addHeader(s, 9, "08 · FLAGSHIP PROOF", "实战落地：持续打磨单一旗舰产品 BlackNote");

  const leftW = 5.52;
  const rightX = MX + leftW + 0.33;
  const rightW = CW - leftW - 0.33; // 6.18

  // Core positioning banner
  addCard(s, MX, 1.46, leftW, 0.96, {
    fill: PAL.amberSoft,
    border: PAL.amber,
    borderPt: 0.75,
  });
  s.addText("不做一次性玩具 Demo —— 用 Olympus4SWE 持续演进同一款小红书风技术笔记社区", {
    x: MX + 0.22,
    y: 1.52,
    w: leftW - 0.44,
    h: 0.84,
    fontFace: FONT_ZH,
    fontSize: 16,
    bold: true,
    color: PAL.amberDeep,
    lineSpacingMultiple: 1.28,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // 3 continuous iterations (F2 / F3 / F5)
  const feats = [
    { id: "F2", title: "双栏详情与楼中楼评论", desc: "详情弹层、代码高亮、多级嵌套回复与窄屏响应式" },
    { id: "F3", title: "自定义收藏夹", desc: "默认/自定义分类管理、一键收藏与防竞态落库" },
    { id: "F5", title: "编辑删除与草稿预览", desc: "已发布笔记修订留痕、草稿实时预览与权限校验" },
  ];
  feats.forEach((f, i) => {
    const fy = 2.6 + i * 0.94;
    addCard(s, MX, fy, leftW, 0.82, {
      fill: PAL.cardSoft,
      border: PAL.border,
    });
    addPill(s, MX + 0.18, fy + 0.22, 0.74, 0.38, f.id, {
      fill: PAL.amber,
      color: PAL.bg,
      fontFace: FONT_EN,
      fontSize: 14.5,
    });
    s.addText(f.title, {
      x: MX + 1.06,
      y: fy + 0.08,
      w: leftW - 1.24,
      h: 0.32,
      fontFace: FONT_ZH,
      fontSize: 16.5,
      bold: true,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(f.desc, {
      x: MX + 1.06,
      y: fy + 0.42,
      w: leftW - 1.24,
      h: 0.32,
      fontFace: FONT_ZH,
      fontSize: 13.5,
      color: PAL.muted,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
  });

  // Bottom 3 KPI cards
  const kpis = [
    { num: "118 / 118", lbl: "自动化测试全通", col: PAL.green, fill: PAL.greenSoft },
    { num: "484s", lbl: "双功能真并发", col: PAL.amberDeep, fill: PAL.amberSoft },
    { num: "0", lbl: "浏览器取证报错", col: PAL.green, fill: PAL.greenSoft },
  ];
  const kgap = 0.15;
  const kw = (leftW - kgap * 2) / 3;
  kpis.forEach((k, i) => {
    const kx = MX + i * (kw + kgap);
    addCard(s, kx, 5.52, kw, 1.22, {
      fill: k.fill,
      border: PAL.border,
    });
    s.addText(k.num, {
      x: kx + 0.08,
      y: 5.66,
      w: kw - 0.16,
      h: 0.54,
      fontFace: FONT_EN,
      fontSize: 23,
      bold: true,
      color: k.col,
      align: "center",
      valign: "middle",
      margin: 0,
    });
    s.addText(k.lbl, {
      x: kx + 0.08,
      y: 6.24,
      w: kw - 0.16,
      h: 0.38,
      fontFace: FONT_ZH,
      fontSize: 13.5,
      bold: true,
      color: PAL.text,
      align: "center",
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
  });

  // Right: Large flagship product screenshot (1360x1402)
  addContainedImage(s, "flagship-blacknote-showcase.png", rightX, 1.46, rightW, 5.28, {
    frame: true,
    frameFill: PAL.cardSoft,
    pad: 0.1,
    caption: "BlackNote 实机产物：收藏夹分类页 + 双栏详情与楼中楼评论",
    captionBold: true,
    captionColor: PAL.text,
  });
}

// ============================================================================
// P10 · Bonus · 两条反直觉工程反思 (1.0m) — Symmetric Twin Cards
// ============================================================================
{
  const s = newSlide(10);
  addHeader(s, 10, "09 · BONUS · ENGINEERING REFLECTIONS", "两条反直觉工程反思：做减法，反更稳");

  const gap = 0.39;
  const cardW = (CW - gap) / 2; // 5.82
  const cardY = 1.5;
  const cardH = 5.22;

  const reflections = [
    {
      pill: "REFLECTION 01",
      title: "不自研 Coding Agent",
      sub: "放弃重复造轮子，专注确定性控制面",
      highlight: "0 内置编码循环",
      highlightDesc: "CI 架构不变量机械锁死，杜绝回退自研",
      bullets: [
        ["果断做减法", "删掉自研编码循环，把边缘修补交给专业外部工具"],
        ["驱动中立封装", "以原生持久 CLI + 标准 MCP 统一编排 pi / opencode / antigravity"],
        ["精力聚焦主战场", "全部投入并发隔离、状态机与独立验货控制面"],
      ],
    },
    {
      pill: "REFLECTION 02",
      title: "从 Rail → Fence（轨道改护栏）",
      sub: "反过度防御本能：拆硬轨道，留硬护栏",
      highlight: "净删 9,269 行代码",
      highlightDesc: "结构更简洁，真实端到端交付反而更稳健",
      bullets: [
        ["识别静态轨道陷阱", "用硬性静态多步 YAML 绑住强模型，交接越多越易串联失真"],
        ["软引导 + 硬护栏", "Markdown Skill 软约束认知，worktree / Test-Diff / Argus 物理兜底"],
        ["第一性原理收敛", "只用确定性代码守不可妥协的边界，释放模型真实推理力"],
      ],
    },
  ];

  reflections.forEach((r, idx) => {
    const x = MX + idx * (cardW + gap);
    addCard(s, x, cardY, cardW, cardH, {
      fill: PAL.cardSoft,
      border: PAL.border,
      topBar: PAL.amber,
    });

    addPill(s, x + 0.3, cardY + 0.28, 1.88, 0.36, r.pill, {
      fill: PAL.amberSoft,
      color: PAL.amberDeep,
      fontFace: FONT_EN,
      fontSize: 13.5,
    });

    s.addText(r.title, {
      x: x + 0.3,
      y: cardY + 0.78,
      w: cardW - 0.6,
      h: 0.46,
      fontFace: FONT_ZH,
      fontSize: 22,
      bold: true,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });

    s.addText(r.sub, {
      x: x + 0.3,
      y: cardY + 1.26,
      w: cardW - 0.6,
      h: 0.34,
      fontFace: FONT_ZH,
      fontSize: 15.5,
      bold: true,
      color: PAL.amber,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });

    // Highlight stat box inside card
    addCard(s, x + 0.3, cardY + 1.74, cardW - 0.6, 0.86, {
      fill: PAL.amberSoft,
      border: PAL.amber,
      borderPt: 0.75,
    });
    s.addText(r.highlight, {
      x: x + 0.48,
      y: cardY + 1.82,
      w: cardW - 0.96,
      h: 0.38,
      fontFace: FONT_ZH,
      fontSize: 20,
      bold: true,
      color: PAL.amberDeep,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(r.highlightDesc, {
      x: x + 0.48,
      y: cardY + 2.22,
      w: cardW - 0.96,
      h: 0.3,
      fontFace: FONT_ZH,
      fontSize: 13.5,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });

    // 3 concise points (even paragraph spacing)
    const runs = [];
    r.bullets.forEach(([k, v], bi) => {
      runs.push({
        text: `▪  ${k}：`,
        options: { fontFace: FONT_ZH, fontSize: 15.5, bold: true, color: PAL.text },
      });
      runs.push({
        text: v,
        options: {
          fontFace: FONT_ZH,
          fontSize: 15.5,
          color: PAL.muted,
          breakLine: bi < r.bullets.length - 1,
          paraSpaceAfter: bi < r.bullets.length - 1 ? 10 : 0,
        },
      });
    });
    s.addText(runs, {
      x: x + 0.3,
      y: cardY + 2.8,
      w: cardW - 0.6,
      h: 2.2,
      lineSpacingMultiple: 1.32,
      valign: "top",
      margin: 0,
      lang: "zh-CN",
    });
  });
}

// ============================================================================
// P11 · Bonus · 亮点与诚实局限：纯视觉零接口黑盒 QA（VisionQA） (1.0m)
// Top 2 symmetric cards (Innovation vs Honest Limitations) + Bottom 2 crisp VisionQA visuals
// ============================================================================
{
  const s = newSlide(11);
  addHeader(s, 11, "10 · BONUS · VISIONQA & LIMITATIONS", "亮点与诚实局限：纯视觉零接口黑盒 QA（VisionQA）");

  const gap = 0.33;
  const colW = (CW - gap) / 2; // 5.85

  // Top-Left: Innovation & Proof
  addCard(s, MX, 1.44, colW, 1.56, {
    fill: PAL.greenSoft,
    border: PAL.green,
    borderPt: 0.9,
    leftBar: PAL.green,
  });
  s.addText("创新实绩 · 像真人一样验前端", {
    x: MX + 0.24,
    y: 1.54,
    w: colW - 0.4,
    h: 0.34,
    fontFace: FONT_ZH,
    fontSize: 17,
    bold: true,
    color: PAL.green,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText(
    [
      { text: "▪  只看截屏、只点鼠标（100px 标尺 + 零业务 API）", options: { fontFace: FONT_ZH, fontSize: 15, color: PAL.text, breakLine: true, paraSpaceAfter: 8 } },
      { text: "▪  8 支完整实录全过，抓出多处单测全绿掩盖的前端缺陷", options: { fontFace: FONT_ZH, fontSize: 15, bold: true, color: PAL.text } },
    ],
    {
      x: MX + 0.24,
      y: 1.98,
      w: colW - 0.4,
      h: 0.92,
      lineSpacingMultiple: 1.3,
      valign: "top",
      margin: 0,
      lang: "zh-CN",
    }
  );

  // Top-Right: Honest Limitations & Future Work
  const rightX = MX + colW + gap;
  addCard(s, rightX, 1.44, colW, 1.56, {
    fill: PAL.card,
    border: PAL.border,
    leftBar: PAL.amber,
  });
  s.addText("诚实局限 & 未来演进方向", {
    x: rightX + 0.24,
    y: 1.54,
    w: colW - 0.4,
    h: 0.34,
    fontFace: FONT_ZH,
    fontSize: 17,
    bold: true,
    color: PAL.amberDeep,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText(
    [
      { text: "▪  当前视觉闭环耗时与算力成本偏高，不适合高频全量跑\n", options: { fontFace: FONT_ZH, fontSize: 15, color: PAL.text } },
      { text: "▪  尚未深度融合进日常主运行时，作为后续核心演进方向", options: { fontFace: FONT_ZH, fontSize: 15, color: PAL.text } },
    ],
    {
      x: rightX + 0.24,
      y: 1.96,
      w: colW - 0.4,
      h: 0.96,
      lineSpacingMultiple: 1.35,
      valign: "top",
      margin: 0,
      lang: "zh-CN",
    }
  );

  // Bottom side-by-side real VisionQA screenshots (1440x900 = 1.60, zero private paths)
  const imgY = 3.16;
  const imgH = 3.62;
  addContainedImage(s, "visionqa-ruler.png", MX, imgY, colW, imgH, {
    frame: true,
    frameFill: PAL.cardSoft,
    pad: 0.1,
    caption: "视觉输入：100px 坐标标尺截屏（零 DOM / 零业务接口）",
    captionBold: true,
    captionColor: PAL.text,
  });
  addContainedImage(s, "visionqa-crosshair.png", rightX, imgY, colW, imgH, {
    frame: true,
    frameFill: PAL.cardSoft,
    pad: 0.1,
    caption: "纯鼠标执行：红点准星 click(106, 121) + 自动步骤取证",
    captionBold: true,
    captionColor: PAL.text,
  });
}

// ============================================================================
// P12 · 总结与 Q&A (0.7m)
// ============================================================================
{
  const s = newSlide(12);
  addHeader(s, 12, "11 · SUMMARY & Q&A", "总结：保护人类注意力，凭可核验信任交付软件");

  // Band 1: 4 symmetric summary pillars
  const pillars = [
    { num: "01", title: "认知正交对齐", desc: "四角色多体讨论 + 顺序剧场，控住范围不跑偏", accent: PAL.amber },
    { num: "02", title: "单框多项目并发", desc: "独立车道与 worktree，零锁冲突、崩溃冷对账", accent: PAL.amber },
    { num: "03", title: "独立防作弊验货", desc: "冷启动 Argus + Test-Diff 拦截弱化断言", accent: PAL.green },
    { num: "04", title: "克制交互 + Nyx", desc: "拆分信任与存活心跳，本地 Markdown 沉淀经验", accent: PAL.green },
  ];
  const pgap = 0.22;
  const pw = (CW - pgap * 3) / 4; // 2.843
  pillars.forEach((p, i) => {
    const px = MX + i * (pw + pgap);
    addCard(s, px, 1.48, pw, 1.94, {
      fill: PAL.cardSoft,
      border: PAL.border,
      topBar: p.accent,
    });
    addPill(s, px + 0.2, 1.7, 0.56, 0.34, p.num, {
      fill: p.accent === PAL.green ? PAL.greenSoft : PAL.amberSoft,
      color: p.accent,
      fontFace: FONT_EN,
      fontSize: 13.5,
    });
    s.addText(p.title, {
      x: px + 0.2,
      y: 2.14,
      w: pw - 0.4,
      h: 0.36,
      fontFace: FONT_ZH,
      fontSize: 17,
      bold: true,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(p.desc, {
      x: px + 0.2,
      y: 2.54,
      w: pw - 0.4,
      h: 0.76,
      fontFace: FONT_ZH,
      fontSize: 14,
      color: PAL.muted,
      lineSpacingMultiple: 1.3,
      valign: "top",
      margin: 0,
      lang: "zh-CN",
    });
  });

  // Band 2: 3 orthogonal R&D tracks (no percentages — keeps consistent with pending CSV)
  s.addText("团队研发分工 · 三条正交协作环路", {
    x: MX,
    y: 3.64,
    w: CW,
    h: 0.34,
    fontFace: FONT_ZH,
    fontSize: 16,
    bold: true,
    color: PAL.amberDeep,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  const tracks = [
    { name: "环路 A · 平台内核与控制面", scope: "状态机、并发调度、分片存储、Test-Diff 门禁" },
    { name: "环路 B · 独立验证与评测体系", scope: "冷启动 Argus、VisionQA 黑盒测试、真机基线" },
    { name: "环路 C · 多体对齐与克制工作台", scope: "四角色剧场、外部驱动封装、L0/L1/L2 交互" },
  ];
  const tgap = 0.24;
  const tw = (CW - tgap * 2) / 3; // 3.85
  tracks.forEach((t, i) => {
    const tx = MX + i * (tw + tgap);
    addCard(s, tx, 4.06, tw, 1.12, {
      fill: PAL.card,
      border: PAL.border,
      leftBar: PAL.amber,
    });
    s.addText(t.name, {
      x: tx + 0.22,
      y: 4.18,
      w: tw - 0.34,
      h: 0.34,
      fontFace: FONT_ZH,
      fontSize: 15.5,
      bold: true,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(t.scope, {
      x: tx + 0.22,
      y: 4.56,
      w: tw - 0.34,
      h: 0.5,
      fontFace: FONT_ZH,
      fontSize: 13.5,
      color: PAL.muted,
      lineSpacingMultiple: 1.25,
      valign: "top",
      margin: 0,
      lang: "zh-CN",
    });
  });

  // Band 3: Closing Q&A Block with OlympusMark (clean 2-row composition, zero overlap)
  const mark = getAssetMeta("olympus-mark.png");
  addCard(s, MX, 5.42, CW, 1.32, {
    fill: PAL.amberSoft,
    border: PAL.amber,
    borderPt: 0.85,
  });

  const qMark = 0.52;
  const qTextW = 3.95;
  const qBlockW = qMark + 0.22 + qTextW;
  const qStartX = (SLIDE_W - qBlockW) / 2;
  s.addImage({
    data: mark.dataUri,
    altText: "OlympusMark",
    x: qStartX,
    y: 5.56,
    w: qMark,
    h: qMark,
  });
  s.addText("Thank You & Q&A", {
    x: qStartX + qMark + 0.22,
    y: 5.54,
    w: qTextW,
    h: 0.56,
    fontFace: FONT_EN,
    fontSize: 28,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
  });
  s.addText("欢迎各位老师提问与批评指正  ·  v0.5.1 全套证据与工程笔记已归档仓库", {
    x: MX,
    y: 6.22,
    w: CW,
    h: 0.38,
    fontFace: FONT_ZH,
    fontSize: 14.5,
    color: PAL.amberDeep,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
}

// ---------- Emit ----------
pres
  .writeFile({ fileName: OUT })
  .then(() => {
    const stat = fs.statSync(OUT);
    console.log(`Generated: ${OUT} (${(stat.size / 1024 / 1024).toFixed(2)} MB)`);
  })
  .catch((err) => {
    console.error("Failed to generate PPTX:", err);
    process.exit(1);
  });

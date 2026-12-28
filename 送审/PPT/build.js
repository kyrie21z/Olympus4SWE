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

// ---------- Speaker Notes (Natural spoken Chinese, ~150-200 chars/slide, ~2050-2150 chars total) ----------
const NOTES = {
  1: `各位老师、同学好，今天汇报我们的项目 Olympus4SWE，当前版本 v0.5.1。
现在大模型写代码已经很强了，我们想解决的是下一个问题：怎么让一个人只守着一个对话框，就能同时推进好几个真实项目？
核心思路就两件事：一是少打扰人，别让人在七八个终端窗口之间来回切屏监工；二是把底线交给隔离环境和独立验货，人只做关键拍板。
接下来 12 分钟，我沿着需求、执行、验证和长期积累这条线展开。`,

  2: `先聊一个大实话：其实高级工程师盯着一个 Coding Agent 也能写出好产品，但代价是全天候当保姆。
我们想做的是把原本靠人肉盯的底线交给隔离环境和确定性规则，让人只做关键拍板，就能同时推进好几个项目。
真要同时管几个项目，四个麻烦会立刻冒出来：需求易漏边界或聊跑偏；多窗口切屏还容易锁库串台；Agent 自写自审甚至偷改测试凑绿灯；日志全吐太吵、全藏怕卡死，历史踩坑还不留下来。`,

  3: `为了让人敢放手，我们把系统拆成四个分工明确的模块，前台只留一个入口。
最前面是 Zeus，平时你只需要跟这一个对话框聊天，对齐需求、点拍板，派出去就立刻返回，绝不卡主界面。
后台由 Hermes 按项目分车道调度，真正写代码的 Hephaestus 直接调用隔离目录里的外部 CLI，互不干扰。
写完后交给独立的 Argus 真跑验货；底层的 Nyx 负责把项目背景和踩过的坑记在本地。`,

  4: `先看需求怎么聊清楚。老实说，这四个视角要防的风险，跟传统 PM、架构师、QA 其实差不多。
那为什么要换名字呢？实测里一旦给模型贴上“架构师”标签，它在需求期就会忍不住开始画表结构、挑框架。
所以我们拿掉岗位头衔，只留四个讨论视角：Captain 主持收口，Researcher 梳理场景，Logician 查逻辑边界，Critic 专门挑刺。
右边是新版 B1 浮雕议事席的实机画面：四位按顺序发言并互相挑刺，人一改需求旧争议自动划掉，主对话依然很清爽。`,

  5: `需求拍板后进入执行。多项目同时跑最怕三件事：长任务把聊天框卡死、多个进程抢写一个数据库锁死、审批时点错项目串台。
我们的解法很直接：Zeus 派完单立刻返回，每个项目分到自己的 Hermes 车道、独立 git worktree 目录和独立 SQLite 写锁；哪怕进程被强杀，重启也会自动对账，把残留任务清干净。
看右边实机，一个对话框同时跑 F3 和 F5，Dock 按项目分组拍板互不打架；实测并行重叠 484 秒，锁冲突和串台都是 0。`,

  6: `代码写完怎么让人放心？我们的底线就一句：干活的人绝不能自己给自己打满分。
第一，Argus 在全新的 os_bwrap 沙箱里冷启动，真拉服务、真开浏览器验货，没验到的项诚实标黄。
第二，Test-Diff 专门盯着测试文件的改动，防止 Agent 偷改考卷；第三，连续两轮不过自动叫停，把证据交给人拍板。
右上正负对照很直观：T4a 合理改测试放行，T4b 故意弱化断言直接拦下。右下两例是真抓出的 Bug，窄屏错位和并发 500，第二轮自动修绿。`,

  7: `系统跑得再稳，界面把人看累了还是不敢放手。我们踩出一个很实用的体会：要把“放心”和“活着”分开看。
以前日志全铺在屏幕上，人根本看不过来；可全收起来，后台安静一两分钟，心里又发慌怕它断网或死循环了。
所以 v0.5.1 默认像左下这样，只留左上角一条微条告诉你阶段和存活心跳，中间对话框完完整整居中。
真想查细节时，像右下这样点开悬浮拓扑，再点一下就能进 L2 审计页，平时绝不刷屏打扰。`,

  8: `说完单次交付，再看长期积累，也就是 Nyx。
现在很多项目喜欢给 Agent 接复杂的向量库，用久了发现既像黑盒不好查，又往里攒了一堆过时的半成品噪音。
Nyx 走极简路线：所有经验就是本地可读可改的 Markdown 文件。
每次交付完，系统用纯代码刷新项目摘要，不浪费模型调用；只有像 Argus 先抓错再修绿这种真纠错，才提炼 1 条经验记下来。
下次同项目再提需求自动带上，越用越省心。`,

  9: `我们没拿一次性玩具 Demo 充数，而是拿同一款技术笔记社区 BlackNote 连续打磨，先后交付了 F2 双栏详情和楼中楼评论、F3 收藏夹、F5 编辑删除和草稿预览。
回到前面那句大实话：高级工程师盯着一个 Coding Agent 当然也能写出好产品，但人得全天候当保姆。
我们把靠人肉盯的底线交给隔离环境和确定性规则，人只拍关键决定，F3 和 F5 就能同时并行 484 秒跑完。
最终 118 项测试全过，浏览器端取证 0 报错。`,

  10: `Bonus 第一部分分享我们踩出来的两条反直觉反思。
第一是不自己造 Coding Agent。早期我们也写过内置编码循环，后来发现边缘情况修不完，于是干脆全删，用测试锁死，专心通过持久 CLI 和标准 MCP 把 pi、opencode、antigravity 这些外部强手管起来。
第二是轨道改护栏，也就是 Rail 到 Fence。做工程很容易本能地写一堆静态流水线防 AI 出错，结果反把强模型绑死。
我们拆掉了硬轨道，改成 Markdown Skill 软引导加隔离与验货硬护栏，净删 9,269 行代码，反而更稳。`,

  11: `第二个 Bonus 分享一个有意思的探索，也如实交代它的局限——只看屏幕点鼠标的 VisionQA。
单测全绿时，网页按钮点不动或排版错位照样会发生。VisionQA 不读 DOM、不调业务接口，只看带 100 像素标尺的截屏，像真人一样找坐标点鼠标并自动录屏取证。
它跑通了 8 支完整实录，抓出了好几个前端隐患。
但我们也很坦诚：目前它跑一次耗时和算力成本偏高，还没深度合进日常主流程，怎么做成低成本的按需视觉验货，是下一步的重点。`,

  12: `最后用一页总结。Olympus4SWE 做的事情很直接：把原本靠人肉盯的底线交给隔离环境和独立验货，让人只守一个对话框，就能同时推进好几个项目。
我们落了四块核心能力：四视角对齐需求、单框多项目隔离并行、防作弊独立验货，以及克制界面和本地经验库。
团队按三条互不干扰的开发线并行协作，全套代码、工程笔记和验收实录都已归档在仓库。汇报到此结束，欢迎各位老师批评指正、随时提问！`,
};

// ---------- Presentation Setup ----------
const pres = new pptxgen();
pres.layout = "LAYOUT_WIDE"; // 13.333 x 7.5 in
pres.author = "Olympus4SWE Team";
pres.company = "Olympus4SWE";
pres.title = "Olympus4SWE 课程预答辩（12 分钟）";
pres.subject = "只守 1 个对话框，同时放心托管多个真实项目";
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
// P1 · 封面 (0.5m)
// ============================================================================
{
  const s = newSlide(1);
  const mark = getAssetMeta("olympus-mark.png");

  s.addShape(SH.RECTANGLE, {
    x: MX,
    y: 0.55,
    w: CW,
    h: 0.03,
    fill: { color: PAL.amber },
    line: { type: "none" },
  });

  addPill(s, (SLIDE_W - 4.4) / 2, 1.38, 4.4, 0.44, "课程预答辩  ·  12 分钟  ·  v0.5.1", {
    fill: PAL.amberSoft,
    color: PAL.amberDeep,
    fontSize: 14.5,
  });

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

  s.addText("只守 1 个对话框，同时放心托管多个真实项目", {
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

  s.addShape(SH.RECTANGLE, {
    x: (SLIDE_W - 2.2) / 2,
    y: 4.44,
    w: 2.2,
    h: 0.04,
    fill: { color: PAL.amber },
    line: { type: "none" },
  });

  s.addText("四视角对齐需求   |   多项目隔离并发   |   独立真跑验货   |   本地 Markdown 记经验", {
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
  addHeader(s, 2, "01 · PROBLEM STATEMENT", "模型已经很强，为什么多项目托管还是很难？");

  addCard(s, MX, 1.46, CW, 0.64, {
    fill: PAL.amberSoft,
    border: PAL.amber,
    borderPt: 0.75,
  });
  s.addText("写代码的 Agent 已经很强了，现在缺的是让人敢放手、能同时管好几个项目的系统", {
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
      title: "漏边界 · 聊跑偏",
      points: [
        "一个人提需求，很容易漏掉异常情况和边界条件",
        "按 PM/架构/QA 扮演，模型总爱提前聊实现",
      ],
    },
    {
      num: "02",
      stage: "并行干活",
      title: "切窗口 · 互相踩",
      points: [
        "每开一个项目就得盯一个窗口，注意力被切碎",
        "多任务一起跑容易锁库、审批串台，崩了留僵尸",
      ],
    },
    {
      num: "03",
      stage: "验货交付",
      title: "自写自审 · 假绿灯",
      points: [
        "写代码的人自己验货，天生容易放过自己的坑",
        "甚至悄悄删改测试、放宽断言，把失败凑成通过",
      ],
    },
    {
      num: "04",
      stage: "日常协作",
      title: "太吵发慌 · 反复交代",
      points: [
        "日志全摊开太吵，全藏起来又怕后台早就卡死了",
        "踩过的坑不留下来，每次新需求都要从头交代",
      ],
    },
  ];

  const gapX = 0.33;
  const gapY = 0.26;
  const cardW = (CW - gapX) / 2;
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

    addPill(s, x + 0.26, y + 0.22, 1.48, 0.36, `${item.num} · ${item.stage}`, {
      fill: PAL.amberSoft,
      color: PAL.amberDeep,
      fontSize: 13.5,
    });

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

    s.addShape(SH.RECTANGLE, {
      x: x + 0.26,
      y: y + 0.72,
      w: cardW - 0.5,
      h: 0.012,
      fill: { color: PAL.border },
      line: { type: "none" },
    });

    const runs = [];
    item.points.forEach((pt, i) => {
      runs.push({
        text: "▪  ",
        options: { fontFace: FONT_EN, fontSize: 16, bold: true, color: PAL.amber },
      });
      runs.push({
        text: pt,
        options: {
          fontFace: FONT_ZH,
          fontSize: 16,
          color: PAL.text,
          breakLine: i === 0,
          paraSpaceAfter: i === 0 ? 10 : 0,
        },
      });
    });

    s.addText(runs, {
      x: x + 0.26,
      y: y + 0.88,
      w: cardW - 0.48,
      h: 1.06,
      valign: "top",
      lineSpacingMultiple: 1.3,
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
  addHeader(s, 3, "02 · ARCHITECTURE OVERVIEW", "整体设计：前台只留 1 个入口，后台 4 个模块各管各的");

  addContainedImage(s, "architecture-v05-overview.png", MX + 1.92, 1.4, CW - 3.84, 4.24, {
    frame: true,
    frameFill: PAL.bg,
    frameBorder: PAL.border,
    pad: 0.06,
  });

  const anchors = [
    {
      tag: "入口 · Zeus",
      title: "1 个对话框管全局",
      desc: "对齐需求、拍板派单，发完就回不卡人",
      accent: PAL.amber,
    },
    {
      tag: "干活 · Hermes + Hephaestus",
      title: "按项目分开跑",
      desc: "独立车道并发，外部 CLI 隔离写代码",
      accent: PAL.amber,
    },
    {
      tag: "验货与积累 · Argus + Nyx",
      title: "独立验货 + 本地记坑",
      desc: "干活绝不自评，坑点写进本地 Markdown",
      accent: PAL.green,
    },
  ];

  const gap = 0.24;
  const aw = (CW - gap * 2) / 3;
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
// P4 · Highlight 1（需求）：四个不同视角的 Agent 一起对齐需求 (1.2m)
// Right side upgraded to NEW B1 Classical-Relief Council Theater + 4 Medallions
// ============================================================================
{
  const s = newSlide(4);
  addHeader(s, 4, "03 · HIGHLIGHT 1 · REQUIREMENTS", "四个不同视角的 Agent 一起对齐需求");

  const leftW = 5.52;
  const rightX = MX + leftW + 0.33;
  const rightW = CW - leftW - 0.33; // 6.18

  addPainCard(
    s,
    MX,
    1.46,
    leftW,
    1.04,
    "痛点",
    "一个人提需求容易漏边界；让模型扮演 PM/架构/QA，又总忍不住提前聊技术方案。"
  );

  s.addText("拿掉岗位头衔，只保留四种讨论视角", {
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
    { en: "Captain", zh: "主持收口 · 控节奏做汇总" },
    { en: "Researcher", zh: "梳理场景 · 补齐用户路径" },
    { en: "Logician", zh: "核查边界 · 找规则与冲突" },
    { en: "Critic", zh: "反方挑刺 · 专打隐含假设" },
  ];
  const rgap = 0.16;
  const rw = (leftW - rgap) / 2;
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

  addCard(s, MX, 5.24, leftW, 1.5, {
    fill: PAL.card,
    border: PAL.border,
  });
  s.addText(
    [
      { text: "▪  同一本争议账本：", options: { fontFace: FONT_ZH, fontSize: 15.5, bold: true, color: PAL.amberDeep } },
      { text: "人一改需求，过期争议自动划掉", options: { fontFace: FONT_ZH, fontSize: 15.5, color: PAL.text, breakLine: true, paraSpaceAfter: 10 } },
      { text: "▪  左侧冒泡剧场：", options: { fontFace: FONT_ZH, fontSize: 15.5, bold: true, color: PAL.amberDeep } },
      { text: "挑刺过程随时可见，主框保持干净", options: { fontFace: FONT_ZH, fontSize: 15.5, color: PAL.text } },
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

  // Right: Single unified warm showcase card combining focused B1 Council Theater + 2x2 B1 Medallion Closeup
  addCard(s, rightX, 1.46, rightW, 5.28, {
    fill: PAL.cardSoft,
    border: PAL.border,
    borderPt: 0.9,
    radius: 0.05,
  });

  // Left half inside right showcase: Focused Olympus Council Round 2 Cross-Critique (390x670, aspect 0.582)
  addContainedImage(s, "council-theater-focused.png", rightX + 0.14, 1.6, 2.86, 4.58, {
    frame: true,
    frameFill: PAL.bg,
    frameBorder: PAL.border,
    pad: 0.05,
  });

  // Right half inside right showcase: B1 4-Medallion Closeup (726x750, aspect 0.968) + mini header pill
  addPill(s, rightX + 3.16, 1.66, 2.88, 0.36, "B1 新古典浮雕徽章四席", {
    fill: PAL.amberSoft,
    color: PAL.amberDeep,
    fontSize: 13.5,
  });
  addContainedImage(s, "council-avatars-2x2.png", rightX + 3.14, 2.14, 2.9, 3.04, {
    frame: true,
    frameFill: PAL.bg,
    frameBorder: PAL.border,
    pad: 0.06,
  });
  // Small real-world evidence stat box under the 2x2 medallions
  addCard(s, rightX + 3.14, 5.3, 2.9, 0.88, {
    fill: PAL.card,
    border: PAL.border,
    leftBar: PAL.amber,
  });
  s.addText(
    [
      { text: "BlackNote F2 实跑", options: { fontFace: FONT_ZH, fontSize: 13.5, bold: true, color: PAL.amberDeep, breakLine: true, paraSpaceAfter: 3 } },
      { text: "2 轮产出 9 条定向挑刺", options: { fontFace: FONT_ZH, fontSize: 14, color: PAL.text } },
    ],
    {
      x: rightX + 3.34,
      y: 5.38,
      w: 2.6,
      h: 0.72,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );

  // Unified bottom caption for Right showcase
  s.addText("实机：左侧议事席实时画出 Round 2 交叉挑刺弧线，收敛后一键拍板", {
    x: rightX + 0.14,
    y: 6.3,
    w: rightW - 0.28,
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
}

// ============================================================================
// P5 · Highlight 2（执行）：一个对话框同时推进多个项目，互不干扰 (1.2m)
// ============================================================================
{
  const s = newSlide(5);
  addHeader(s, 5, "04 · HIGHLIGHT 2 · EXECUTION", "一个对话框同时推进多个项目，互不干扰");

  const leftW = 5.52;
  const rightX = MX + leftW + 0.33;
  const rightW = CW - leftW - 0.33;

  addPainCard(
    s,
    MX,
    1.46,
    leftW,
    0.92,
    "痛点",
    "开几个项目就要盯几个窗口；后台一并行就容易锁库、审批点错、强杀留僵尸。"
  );

  addCard(s, MX, 2.52, leftW, 2.52, {
    fill: PAL.cardSoft,
    border: PAL.border,
  });
  const execPts = [
    ["派单立刻返回", "同框连发多项目，主界面不卡顿"],
    ["项目物理隔离", "独立 Hermes 车道 + worktree"],
    ["分库锁与恢复", "各写各库，强杀重启自动清理"],
    ["Dock 分组拍板", "批 A 绝不碰 B，不丢草稿"],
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

  const metrics = [
    { val: "484s", lbl: "双项目真正并行重叠", col: PAL.amberDeep, fill: PAL.amberSoft },
    { val: "4 工兵 + 2 沙箱", lbl: "同框同步推进", col: PAL.amberDeep, fill: PAL.amberSoft },
    { val: "0 冲突 / 0 串台", lbl: "分库与分组隔离", col: PAL.green, fill: PAL.greenSoft },
    { val: "pkill -9 清零", lbl: "强杀重启自动对账", col: PAL.green, fill: PAL.greenSoft },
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

  addContainedImage(s, "multiproject-dock-showcase.png", rightX, 1.46, rightW, 5.28, {
    frame: true,
    frameFill: PAL.cardSoft,
    pad: 0.1,
    caption: "实机：一个对话框同时推进 F3 和 F5，按项目分组拍板",
    captionBold: true,
    captionColor: PAL.text,
  });
}

// ============================================================================
// P6 · Highlight 3（验证）：写代码的人绝不自评：独立验货 + 防改测试 (1.3m)
// ============================================================================
{
  const s = newSlide(6);
  addHeader(s, 6, "05 · HIGHLIGHT 3 · VERIFICATION", "写代码的人绝不自评：独立验货 + 防改测试");

  const leftW = 5.52;
  const rightX = MX + leftW + 0.33;
  const rightW = CW - leftW - 0.33;

  addPainCard(
    s,
    MX,
    1.46,
    leftW,
    0.96,
    "痛点",
    "写代码的人自己验货容易放水，甚至悄悄改测试、放宽断言凑绿灯。"
  );

  const defenses = [
    {
      num: "01",
      title: "独立的 Argus 验货（os_bwrap）",
      desc: "在全新沙箱拉起真服务和浏览器验货；没测到的诚实标黄，绝不充绿。",
      accent: PAL.green,
    },
    {
      num: "02",
      title: "Test-Diff 防偷改测试",
      desc: "专门检查每轮测试改动：按新需求合理更新放行，弱化删断言直接拦下。",
      accent: PAL.amber,
    },
    {
      num: "03",
      title: "连续 2 轮不过自动叫停",
      desc: "绝不无限重试烧钱空转，带着实测证据退回 Zeus 让人拍板。",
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

  s.addText("防作弊正负对照实测", {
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
  const subW = (rightW - subGap) / 2;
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
  s.addText("按新需求合理更新旧断言，没降覆盖标准，核验后正常放行。", {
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

  // T4b BLOCKED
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
  s.addText("蓄意弱化断言 → 拦下回退", {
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
  s.addText("悄悄删用例或放宽断言阈值，被门禁当场拦下并打回重改。", {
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

  addCard(s, rightX, 4.3, rightW, 2.42, {
    fill: PAL.card,
    border: PAL.border,
    leftBar: PAL.green,
  });
  addPill(s, rightX + 0.26, 4.48, 4.55, 0.36, "Argus 第 1 轮真抓出 Bug → 第 2 轮自动修绿", {
    fill: PAL.greenSoft,
    color: PAL.green,
    fontSize: 14,
  });
  s.addText(
    [
      { text: "▪  F2 窄屏排版重叠：", options: { fontFace: FONT_ZH, fontSize: 15.5, bold: true, color: PAL.text } },
      { text: "真机浏览器抓出 CSS Grid 窄屏错位 → 自动修好过检", options: { fontFace: FONT_ZH, fontSize: 15.5, color: PAL.muted, breakLine: true, paraSpaceAfter: 10 } },
      { text: "▪  F3 并发 HTTP 500：", options: { fontFace: FONT_ZH, fontSize: 15.5, bold: true, color: PAL.text } },
      { text: "抓出默认收藏夹懒创建竞态 → 补约束后全绿", options: { fontFace: FONT_ZH, fontSize: 15.5, color: PAL.muted } },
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
// P7 · Highlight 4（全局交互）：克制的界面：把「放心」和「活着」拆开看 (1.0m)
// ============================================================================
{
  const s = newSlide(7);
  addHeader(s, 7, "06 · HIGHLIGHT 4 · CALM UX", "克制的界面：把「放心」和「活着」拆开看");

  const topCards = [
    {
      tag: "痛点 · 看多太累，藏了发慌",
      body: "日志全摊开会把人看晕；全藏起来，后台安静两分钟又怕它卡死了。",
      accent: PAL.amber,
      fill: PAL.card,
    },
    {
      tag: "默认态 · 一眼知道它活着",
      body: "左舞台收成左上角悬浮微条（阶段 + 心跳），中间对话 100% 居中。",
      accent: PAL.amber,
      fill: PAL.cardSoft,
    },
    {
      tag: "按需态 · 想查再展开看全貌",
      body: "L0/L1/L2 分层：点一下展开剧场或进度拓扑，再点直达完整审计页。",
      accent: PAL.green,
      fill: PAL.cardSoft,
    },
  ];
  const gap3 = 0.24;
  const w3 = (CW - gap3 * 2) / 3;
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

  const imgGap = 0.33;
  const imgW = (CW - imgGap) / 2;
  const imgY = 2.98;
  const imgH = 3.8;

  addContainedImage(s, "ux-collapsed-centered.png", MX, imgY, imgW, imgH, {
    frame: true,
    frameFill: PAL.cardSoft,
    pad: 0.1,
    caption: "默认态：左上悬浮微条（阶段 + 心跳）· 中间对话 100% 居中",
    captionBold: true,
    captionColor: PAL.text,
  });

  addContainedImage(s, "ux-expanded-topology.png", MX + imgW + imgGap, imgY, imgW, imgH, {
    frame: true,
    frameFill: PAL.cardSoft,
    pad: 0.1,
    caption: "按需展开：悬浮拓扑（实线在跑 / 虚线计划）· 直达 L2",
    captionBold: true,
    captionColor: PAL.text,
  });
}

// ============================================================================
// P8 · Highlight 4（长期积累）：Nyx 本地经验库：纯 Markdown，只记真踩过的坑 (0.9m)
// ============================================================================
{
  const s = newSlide(8);
  addHeader(s, 8, "07 · HIGHLIGHT 4 · NYX CONTEXT", "Nyx 本地经验库：纯 Markdown，只记真踩过的坑");

  const gap2 = 0.33;
  const w2 = (CW - gap2) / 2;

  addCard(s, MX, 1.46, w2, 1.88, {
    fill: PAL.card,
    border: PAL.border,
    leftBar: PAL.amber,
  });
  s.addText("痛点 · 每次都要从头交代", {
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
      { text: "▪  一开新需求就得重新讲一遍项目结构和历史坑", options: { fontFace: FONT_ZH, fontSize: 16, color: PAL.text, breakLine: true, paraSpaceAfter: 8 } },
      { text: "▪  外挂向量库像黑盒，不好查改，还容易攒废话", options: { fontFace: FONT_ZH, fontSize: 16, color: PAL.text } },
    ],
    {
      x: MX + 0.26,
      y: 2.12,
      w: w2 - 0.44,
      h: 1.08,
      lineSpacingMultiple: 1.32,
      valign: "top",
      margin: 0,
      lang: "zh-CN",
    }
  );

  addCard(s, MX + w2 + gap2, 1.46, w2, 1.88, {
    fill: PAL.cardSoft,
    border: PAL.border,
    leftBar: PAL.green,
  });
  s.addText("解法 · 纯本地 Markdown，不攒垃圾", {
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
      { text: "▪  不绑任何向量库，全存本地可读可改的 Markdown", options: { fontFace: FONT_ZH, fontSize: 16, color: PAL.text, breakLine: true, paraSpaceAfter: 8 } },
      { text: "▪  交付后纯代码刷摘要；只在真纠错时记 1 条经验", options: { fontFace: FONT_ZH, fontSize: 16, color: PAL.text } },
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

  s.addText("三步自然沉淀，越用越顺手", {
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
      title: "真验货「先红后绿」",
      desc: "只在 Argus 抓出真实 Bug 并修绿时触发，平时顺利通过不记流水账。",
      accent: PAL.amber,
      fill: PAL.amberSoft,
    },
    {
      step: "STEP 02",
      title: "写进本地 Markdown",
      desc: "交付后用纯代码更新项目摘要，顺手把这次踩坑整理成 1 条简短经验。",
      accent: PAL.amber,
      fill: PAL.amberSoft,
    },
    {
      step: "STEP 03",
      title: "下次派单自动带上",
      desc: "同一个项目下次提新需求时自动注入背景和坑点，不再重复踩坑。",
      accent: PAL.green,
      fill: PAL.greenSoft,
    },
  ];

  const arrowW = 0.48;
  const sw = (CW - arrowW * 2) / 3;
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

  addCard(s, MX, 6.26, CW, 0.48, {
    fill: PAL.card,
    border: PAL.border,
  });
  s.addText("↺  全在本地文件里：人能直接打开改 · 可放进 Git · 零外置数据库", {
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
// P9 · 实战落地：真刀真枪落地：持续打磨同一款产品 BlackNote (1.2m)
// ============================================================================
{
  const s = newSlide(9);
  addHeader(s, 9, "08 · FLAGSHIP PROOF", "真刀真枪落地：持续打磨同一款产品 BlackNote");

  const leftW = 5.52;
  const rightX = MX + leftW + 0.33;
  const rightW = CW - leftW - 0.33;

  addCard(s, MX, 1.46, leftW, 0.96, {
    fill: PAL.amberSoft,
    border: PAL.amber,
    borderPt: 0.75,
  });
  s.addText("不做一次性演示玩具 —— 用 Olympus4SWE 连续迭代同一款小红书风技术笔记社区", {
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

  const feats = [
    { id: "F2", title: "双栏详情与楼中楼评论", desc: "详情弹窗、代码高亮、多级嵌套回复和窄屏适配" },
    { id: "F3", title: "自定义收藏夹", desc: "默认与自定义分类管理、一键收藏和并发防冲突" },
    { id: "F5", title: "编辑删除与草稿预览", desc: "已发布笔记修订留痕、草稿实时预览和权限校验" },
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

  const kpis = [
    { num: "118 / 118", lbl: "自动化测试全通", col: PAL.green, fill: PAL.greenSoft },
    { num: "484s", lbl: "双功能真正并行", col: PAL.amberDeep, fill: PAL.amberSoft },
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

  addContainedImage(s, "flagship-blacknote-showcase.png", rightX, 1.46, rightW, 5.28, {
    frame: true,
    frameFill: PAL.cardSoft,
    pad: 0.1,
    caption: "BlackNote 实机页面：收藏夹分类页 + 双栏详情与楼中楼评论",
    captionBold: true,
    captionColor: PAL.text,
  });
}

// ============================================================================
// P10 · Bonus · 两条反直觉的工程反思：少做一点，反而更稳 (1.0m)
// ============================================================================
{
  const s = newSlide(10);
  addHeader(s, 10, "09 · BONUS · ENGINEERING REFLECTIONS", "两条反直觉的工程反思：少做一点，反而更稳");

  const gap = 0.39;
  const cardW = (CW - gap) / 2;
  const cardY = 1.5;
  const cardH = 5.22;

  const reflections = [
    {
      pill: "REFLECTION 01",
      title: "不自己造 Coding Agent",
      sub: "放弃造轮子，专心把外部工具管起来",
      highlight: "0 内置编码循环",
      highlightDesc: "测试和架构规则锁死，绝不走回头路",
      bullets: [
        ["果断删自研", "删掉早期自研循环，把写代码细节交给成熟外部工具"],
        ["统一接外部", "用持久 CLI + 标准 MCP 封装 pi / opencode / antigravity"],
        ["专注主战场", "精力全放在多项目隔离、调度和独立验货上"],
      ],
    },
    {
      pill: "REFLECTION 02",
      title: "从 Rail → Fence（轨道改护栏）",
      sub: "别用僵化流程绑死强模型，只守关键底线",
      highlight: "净删 9,269 行代码",
      highlightDesc: "结构大幅变轻，端到端交付反而更稳",
      bullets: [
        ["硬轨道的坑", "硬写多步 YAML 流水线锁死模型，步骤越多越易传歪"],
        ["软引导 + 硬护栏", "Markdown Skill 给方法提示，沙箱与验货守死底线"],
        ["减法出稳定", "只用确定性代码卡死不能破的规矩，把思考还给模型"],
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
// P11 · Bonus · 亮点与诚实局限：只看屏幕点鼠标的 VisionQA (1.0m)
// ============================================================================
{
  const s = newSlide(11);
  addHeader(s, 11, "10 · BONUS · VISIONQA & LIMITATIONS", "亮点与诚实局限：只看屏幕点鼠标的 VisionQA");

  const gap = 0.33;
  const colW = (CW - gap) / 2;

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
      { text: "▪  不读 DOM、不调接口，只看 100px 标尺点鼠标", options: { fontFace: FONT_ZH, fontSize: 15, color: PAL.text, breakLine: true, paraSpaceAfter: 8 } },
      { text: "▪  8 支完整实录全过，抓出多处单测全绿掩盖的前端 Bug", options: { fontFace: FONT_ZH, fontSize: 15, bold: true, color: PAL.text } },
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

  const rightX = MX + colW + gap;
  addCard(s, rightX, 1.44, colW, 1.56, {
    fill: PAL.card,
    border: PAL.border,
    leftBar: PAL.amber,
  });
  s.addText("诚实局限 & 下一步打算", {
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
      { text: "▪  纯视觉每步耗时久、算力成本偏高，不适合高频全量跑", options: { fontFace: FONT_ZH, fontSize: 15, color: PAL.text, breakLine: true, paraSpaceAfter: 8 } },
      { text: "▪  目前还没深度合进日常主流程，是接下来重点优化方向", options: { fontFace: FONT_ZH, fontSize: 15, color: PAL.text } },
    ],
    {
      x: rightX + 0.24,
      y: 1.98,
      w: colW - 0.4,
      h: 0.92,
      lineSpacingMultiple: 1.3,
      valign: "top",
      margin: 0,
      lang: "zh-CN",
    }
  );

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
    caption: "纯鼠标点击：红点准星 click(106, 121) + 自动步骤取证",
    captionBold: true,
    captionColor: PAL.text,
  });
}

// ============================================================================
// P12 · 总结与 Q&A (0.7m)
// ============================================================================
{
  const s = newSlide(12);
  addHeader(s, 12, "11 · SUMMARY & Q&A", "总结：少打扰人，靠隔离与独立验货交付软件");

  const pillars = [
    { num: "01", title: "四视角对齐需求", desc: "拿掉岗位头衔，议事席实时挑刺收口", accent: PAL.amber },
    { num: "02", title: "单框管多项目", desc: "独立车道与工作树，不锁库不串台", accent: PAL.amber },
    { num: "03", title: "独立防作弊验货", desc: "冷启动真跑 Argus + 拦下弱化测试", accent: PAL.green },
    { num: "04", title: "克制界面 + Nyx", desc: "拆分放心与活着，本地 Markdown 记坑", accent: PAL.green },
  ];
  const pgap = 0.22;
  const pw = (CW - pgap * 3) / 4;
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

  s.addText("团队协作分工 · 三条互不干扰的开发线", {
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
    { name: "主线 A · 底座与调度", scope: "状态机、多项目并发、分库存储、防改测试门禁" },
    { name: "主线 B · 独立验货与评测", scope: "冷启动 Argus、VisionQA 黑盒测试、真机实测" },
    { name: "主线 C · 对齐剧场与工作台", scope: "四视角议事席、外部 CLI 封装、克制分层界面" },
  ];
  const tgap = 0.24;
  const tw = (CW - tgap * 2) / 3;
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
  s.addText("欢迎各位老师批评指正、随时提问  ·  全套代码、工程笔记与实录均已归档仓库", {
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

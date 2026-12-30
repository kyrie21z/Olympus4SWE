#!/usr/bin/env node
/**
 * Olympus4SWE 2026-12-31 Pre-Defense Presentation Deck Builder (12 slides / 12 min)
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
  1: `各位老师、同学好，今天汇报我们的项目 Olympus4SWE，当前版本 v0.6.0。
现在大模型写代码已经很强了，我们想解决的是下一个问题：怎么让一个人只守着一个对话框，就能同时放心推进好几个真实项目？
核心思路就两件事：一是少打扰人，把界面做到极简克制，别让人在七八个终端窗口之间来回切屏监工；二是把底线交给隔离环境和冷启动独立验货，人只做关键拍板。
接下来 12 分钟，我沿着需求对齐、并发执行、独立验货和跨轮上下文演进这条线展开。`,

  2: `先聊一个大实话：其实高级工程师盯着一个 Coding Agent 也能写出好产品，但代价是全天候当保姆。
我们想做的是把原本靠人肉盯的底线交给隔离环境和确定性规则，让人只做关键拍板，就能同时推进好几个项目。
真要同时管几个项目，四个麻烦会立刻冒出来：需求易漏边界或聊跑偏；多窗口切屏还容易锁库串台；Agent 自写自审甚至偷改测试凑绿灯；日志全吐太吵、全藏怕卡死，历史踩坑也留不到下一轮。`,

  3: `为了让人敢放手，我们把系统拆成六个边界清晰的实体，前台只留一个入口。
最前面是 Zeus 主控裁决，开工前由 Olympus Council 四席铜版圆章议事席多视角挑刺收口。
确认后交由 Hermes 按项目分车道编排调度，真正写代码的 Hephaestus 走外部 CLI，在独立 git worktree、write_scope 和 DiffGate 三重物理围栏内施工。
写完由冷启动的 Argus 独立验货并用零胶囊绿灯收据替人减负；底层的 Nyx 跨轮演进上下文系统把项目摘要和真实踩坑落成本地 Markdown，下轮自动带入。`,

  4: `先看需求怎么聊清楚。老实说，这四个视角要防的风险，跟传统 PM、架构师、QA 其实差不多。
那为什么要换名字呢？实测里一旦给模型贴上“架构师”标签，它在需求期就会忍不住开始画表结构、挑框架。
所以我们拿掉岗位头衔，只留 Olympus Council 四个讨论视角：Captain 主持收口，Researcher 梳理场景，Logician 查逻辑边界，Critic 专门挑刺。
右边是 v0.6.0 实机画面：T3 极简无边界顶栏配 B1 四席铜版圆章议事席，四位轮流发言交叉挑刺，并自动带入上轮 Nyx 沉淀的窄屏排版教训。`,

  5: `需求拍板后进入执行。多项目同时跑最怕三件事：长任务把聊天框卡死、多个进程抢写一个数据库锁死、越界乱改文件或强杀留僵尸。
我们的解法很直接：Zeus 派完单立刻返回，每个项目分到独立的 Hermes 异步车道和 SQLite 分库写锁；Hephaestus 在独立 git worktree 里受 write_scope 白名单和 DiffGate 硬围栏约束施工，哪怕强杀重启也能自动冷对账清零。
看右边 v0.6.0 的 L2 四列动态执行拓扑：Zeus 派单、Hermes 编排、Hephaestus 执行与计划、Argus 必过护栏一字排开；实测双项目并行重叠 484 秒，锁冲突和串台都是 0。`,

  6: `代码写完怎么让人放心？我们的底线就一句：干活的人绝不能自己给自己打满分。
第一，Argus 在全新 os_bwrap 沙箱里冷启动，真拉服务、真开浏览器验货，没验到的项诚实标黄，通过后用零胶囊绿灯收据帮人消减审阅负担。
第二，Test-Diff 专门盯着测试改动，防止 Agent 偷改考卷；第三，连续两轮不过自动叫停，带证据交人拍板。
右上正负对照很直观：T4a 合理改测试放行，T4b 故意弱化断言当场拦下。右下是 BlackNote v2 双轮真机战果：首轮真抓出 390px 顶栏溢出和中屏底栏重叠，返工修绿从 13/16 到 16/16 并沉淀进 Nyx，次轮首次验货 13/13 一次全过、零排版返工。`,

  7: `系统跑得再稳，界面把人看累了还是不敢放手。我们踩出一个很实用的体会：要把“放心”和“活着”拆开看。
以前日志全铺、重框胶囊堆满屏，人根本看不过来；可全收起来，后台安静两分钟心里又发慌。
所以 v0.6.0 把 L0 主台做成左图这种极简质感：无边界顶栏、左侧三项目脉冲、官方模型品牌图标，交付完直接给出 Argus 零胶囊绿灯验货收据。
平时一眼确认它活着且验货绿灯；真想核查细节时，像右图一键点开完整验货证据包，逐条清单和真实截图画廊全在手边，也能直达 L2 拓扑。`,

  8: `说完单次交付，再看跨轮演进，也就是 Nyx 上下文系统——我们不用黑盒外挂向量库，而是走纯本地极简路线。
Nyx 走极简路线：所有偏好、项目摘要和避坑教训全存成本地可读可改的 Markdown 文件。
交付后纯代码刷新项目摘要，不浪费模型调用；只有当 Argus 真抓错再修绿时，才确定性记 1 条教训。
下一轮开工前，系统把受控 2,000 字符以内的项目背景和教训自动注入 Olympus Council。BlackNote v2 实测里，第二轮召回 2 条排版教训后首次 13/13 一次通过，零排版返工，总耗时从 26 分 36 秒缩到 17 分 13 秒，省了 35%。`,

  9: `我们没拿一次性玩具 Demo 充数，而是用 Olympus4SWE 持续打磨同一款技术笔记社区 BlackNote v2，先后交付了多图瀑布流与双栏楼中楼详情、自定义收藏夹，以及编辑删除和跨轮响应式回归。
右边是线上 3001 端口实拍的 BlackNote v2：极简黑白编辑部排版，自带 7 张真实图文封面和多图画廊角标。
回到前面那句大实话：把靠人肉盯的底线交给物理围栏和独立验货，人只拍关键决定，就能稳稳迭代真实产品。
最终 BlackNote v2 达到 144 项测试全绿，500 篇真图压测 772 RPS、P95 不足 5 毫秒，第二轮跨轮验货 13/13 一次过且零浏览器报错。`,

  10: `Bonus 第一部分分享我们踩出来的两条反直觉反思。
第一是不自己造 Coding Agent。早期我们也写过内置编码循环，后来发现边缘情况修不完，于是干脆全删，用架构测试锁死，专心通过持久 CLI 和标准 MCP 把 pi、opencode、antigravity 这些外部强手管起来。
第二是轨道改护栏，也就是 Rail 到 Fence。做工程很容易本能地写一堆静态流水线防 AI 出错，结果反把强模型绑死。
我们拆掉了硬轨道，改成 Markdown Skill 软引导加 worktree、write_scope、DiffGate 和独立验货硬护栏，净删 9,269 行代码，反而更稳。`,

  11: `第二个 Bonus 分享一个有意思的探索，也如实交代它的局限——只看屏幕点鼠标的 VisionQA。
单测全绿时，网页按钮点不动或排版错位照样会发生。VisionQA 不读 DOM、不调业务接口，只看带 100 像素标尺的截屏，像真人一样找坐标点鼠标并自动录屏取证。
它跑通了 8 支完整实录，抓出了好几个前端隐患。
但我们也很坦诚：目前它跑一次耗时和算力成本偏高，还没深度合进日常主流程，怎么做成低成本的按需视觉验货，是下一步的重点。`,

  12: `最后用一页总结。Olympus4SWE v0.6.0 做的事情很直接：把原本靠人肉盯的底线交给物理围栏和冷启动独立验货，让人只守一个对话框，就能同时放心托管多个真实项目。
我们打通了六实体完整闭环：Zeus 极简主控、Olympus Council 四席对齐、Hermes 隔离调度、Hephaestus 围栏施工、Argus 独立验货，以及 Nyx 跨轮演进上下文系统。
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
  s.addText("Olympus4SWE · v0.6.0 课程预答辩", {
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

  addPill(s, (SLIDE_W - 4.4) / 2, 1.38, 4.4, 0.44, "课程预答辩  ·  12 分钟  ·  v0.6.0", {
    fill: PAL.amberSoft,
    color: PAL.amberDeep,
    fontSize: 14.5,
  });

  const logoSize = 1.0;
  const wordW = 6.35;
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

  s.addText("四视角对齐需求   |   多项目隔离并发   |   冷启动独立验货   |   Nyx 跨轮演进上下文", {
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

  const teamCardW = 9.8;
  addCard(s, (SLIDE_W - teamCardW) / 2, 5.76, teamCardW, 0.78, {
    fill: PAL.card,
    border: PAL.border,
  });
  s.addText("汇报团队：张琰翔 · 何承泽 · 章家齐 · 罗愉博 · 张翔 · 胡钰杰    ·    2026-12-31", {
    x: (SLIDE_W - teamCardW) / 2,
    y: 5.76,
    w: teamCardW,
    h: 0.78,
    fontFace: FONT_ZH,
    fontSize: 14.5,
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
        "按 PM / 架构 / QA 扮演，模型总爱提前聊实现",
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
// P3 · 六实体统一架构 (1.0m) — Top Visual + 3 Bottom Anchors
// ============================================================================
{
  const s = newSlide(3);
  addHeader(s, 3, "02 · ARCHITECTURE OVERVIEW", "整体设计：前台只留 1 个入口，后台六实体各守边界");

  addContainedImage(s, "architecture-v06-overview.png", MX + (CW - 8.62) / 2, 1.38, 8.62, 4.26, {
    frame: true,
    frameFill: PAL.bg,
    frameBorder: PAL.border,
    pad: 0.04,
  });

  const anchors = [
    {
      tag: "入口与对齐 · Zeus + Council",
      title: "1 个对话框 + B1 四席议事",
      desc: "主控裁决不卡顿，四席挑刺定标准",
      accent: PAL.amber,
    },
    {
      tag: "编排与施工 · Hermes + Hephaestus",
      title: "按项目分车道隔离施工",
      desc: "独立车道 + worktree / DiffGate 围栏",
      accent: PAL.amber,
    },
    {
      tag: "验货与演进 · Argus + Nyx",
      title: "冷启动验货 + 跨轮上下文",
      desc: "独立沙箱绿灯，本地 Markdown 演进",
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
    "一个人提需求容易漏边界；让模型扮演 PM / 架构 / QA，又总忍不住提前聊技术方案。"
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

  // Right: v0.6.0 T3 Minimalist Workbench + B1 Copperplate Medallion Council Theater
  addCard(s, rightX, 1.46, rightW, 5.28, {
    fill: PAL.cardSoft,
    border: PAL.border,
    borderPt: 0.9,
    radius: 0.05,
  });

  addContainedImage(s, "council-b1-v06.png", rightX + 0.14, 1.58, rightW - 0.28, 4.54, {
    frame: true,
    frameFill: PAL.bg,
    frameBorder: PAL.border,
    pad: 0.05,
  });

  s.addText("实机（v0.6.0）：B1 四席铜版圆章圆桌挑刺 · 自动带入 Nyx 教训", {
    x: rightX + 0.14,
    y: 6.24,
    w: rightW - 0.28,
    h: 0.4,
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
    ["Zeus 派单即返", "多项目同框连发，主界面不卡顿"],
    ["Hermes 分车道", "按项目隔离调度与 SQLite 分库锁"],
    ["Hephaestus", "worktree + write_scope + DiffGate"],
    ["崩溃自动对账", "强杀清零孤儿进程，切项不丢草稿"],
  ];
  const execRuns = [];
  execPts.forEach(([k, v], i) => {
    execRuns.push({
      text: `▪  ${k}：`,
      options: { fontFace: FONT_ZH, fontSize: 14.5, bold: true, color: PAL.amberDeep },
    });
    execRuns.push({
      text: v,
      options: {
        fontFace: FONT_ZH,
        fontSize: 14.5,
        color: PAL.text,
        breakLine: i < execPts.length - 1,
        paraSpaceAfter: i < execPts.length - 1 ? 12 : 0,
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

  addContainedImage(s, "l2-dynamic-topology-v06.png", rightX, 1.46, rightW, 5.28, {
    frame: true,
    frameFill: PAL.cardSoft,
    pad: 0.1,
    caption: "L2 四列动态拓扑：Zeus → Hermes → Hephaestus → Argus",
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
      title: "Argus 冷启动独立验货与注意力消减",
      desc: "全新 os_bwrap 沙箱重启真服务与浏览器；零胶囊绿灯收据减负，未测诚实标黄。",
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
  addPill(s, rightX + 0.26, 4.48, 5.15, 0.36, "Argus 实机战果：先抓真 Bug → 沉淀教训 → 跨轮一次过", {
    fill: PAL.greenSoft,
    color: PAL.green,
    fontSize: 13.5,
  });
  s.addText(
    [
      { text: "▪  首轮真抓两处排版硬伤：", options: { fontFace: FONT_ZH, fontSize: 15, bold: true, color: PAL.text } },
      { text: "390px 顶栏溢出与中屏底栏重叠，返工修绿（13/16 → 16/16）", options: { fontFace: FONT_ZH, fontSize: 15, color: PAL.muted, breakLine: true, paraSpaceAfter: 10 } },
      { text: "▪  次轮（R2）13/13 一次过：", options: { fontFace: FONT_ZH, fontSize: 15, bold: true, color: PAL.text } },
      { text: "自动带入 2 条先红后绿教训，跨轮零排版返工", options: { fontFace: FONT_ZH, fontSize: 15, color: PAL.muted } },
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
// P7 · Highlight 4（全局交互）：克制的界面：L0 极简专注，把「放心」和「活着」拆开看 (1.0m)
// ============================================================================
{
  const s = newSlide(7);
  addHeader(s, 7, "06 · HIGHLIGHT 4A · CALM UX", "克制的界面：L0 极简专注，把「放心」和「活着」拆开看");

  const topCards = [
    {
      tag: "痛点 · 重框刷屏太累，全藏发慌",
      body: "日志和胶囊堆满屏会把人看晕；全藏起来，后台安静两分钟又怕它卡死了。",
      accent: PAL.amber,
      fill: PAL.card,
    },
    {
      tag: "L0 主台 · 极简聚焦一眼放心",
      body: "无边界顶栏、三项目脉冲与官方模型图标；交付直出 Argus 零胶囊绿灯收据。",
      accent: PAL.amber,
      fill: PAL.cardSoft,
    },
    {
      tag: "按需下钻 · 证据与拓扑一键展开",
      body: "点开收据即看逐条清单与真实截图画廊，点微条直达 L2 四列动态执行拓扑。",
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
      fontSize: 15.5,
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
      fontSize: 14.5,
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

  addContainedImage(s, "l0-workbench-v06.png", MX, imgY, imgW, imgH, {
    frame: true,
    frameFill: PAL.cardSoft,
    pad: 0.1,
    caption: "L0 极简主台：无边界顶栏 · 三项目脉冲 · 零胶囊绿灯收据",
    captionBold: true,
    captionColor: PAL.text,
  });

  addContainedImage(s, "verify-evidence-v06.png", MX + imgW + imgGap, imgY, imgW, imgH, {
    frame: true,
    frameFill: PAL.cardSoft,
    pad: 0.1,
    caption: "按需下钻：Argus 完整验货证据包 · 逐条清单与真实截图画廊",
    captionBold: true,
    captionColor: PAL.text,
  });
}

// ============================================================================
// P8 · Highlight 4（跨轮演进）：Nyx 跨轮演进上下文系统 (0.9m)
// ============================================================================
{
  const s = newSlide(8);
  addHeader(s, 8, "07 · HIGHLIGHT 4B · NYX CONTEXT SYSTEM", "Nyx 跨轮演进上下文系统：纯本地 Markdown，只记真踩过的坑");

  const leftW = 5.52;
  const rightX = MX + leftW + 0.33;
  const rightW = CW - leftW - 0.33;

  // Pain + Solution compact card
  addCard(s, MX, 1.46, leftW, 1.32, {
    fill: PAL.card,
    border: PAL.border,
    leftBar: PAL.amber,
  });
  s.addText(
    [
      { text: "痛点：", options: { fontFace: FONT_ZH, fontSize: 14.5, bold: true, color: PAL.amberDeep } },
      { text: "新需求总要重讲背景；外挂向量库像黑盒还攒噪音。", options: { fontFace: FONT_ZH, fontSize: 14.5, color: PAL.text, breakLine: true, paraSpaceAfter: 8 } },
      { text: "解法：", options: { fontFace: FONT_ZH, fontSize: 14.5, bold: true, color: PAL.green } },
      { text: "纯本地 Markdown，零向量库，按项目 slug 隔离召回。", options: { fontFace: FONT_ZH, fontSize: 14.5, color: PAL.text } },
    ],
    {
      x: MX + 0.24,
      y: 1.54,
      w: leftW - 0.42,
      h: 1.16,
      valign: "middle",
      lineSpacingMultiple: 1.3,
      margin: 0,
      lang: "zh-CN",
    }
  );

  // 3-step deterministic evolution loop
  const steps = [
    {
      num: "01",
      title: "真验货「先红后绿」才记教训",
      desc: "纯代码刷项目摘要，仅 Argus 真抓错修绿时沉淀教训",
      accent: PAL.amber,
    },
    {
      num: "02",
      title: "作用域隔离与新鲜度守卫",
      desc: "按绑定项目召回并排除归档，零 handoff 污染",
      accent: PAL.amber,
    },
    {
      num: "03",
      title: "下轮四席对齐受控自动注入",
      desc: "注入 ≤2,000 字符与 Top-3 教训，写码前拦截旧坑",
      accent: PAL.green,
    },
  ];
  steps.forEach((st, i) => {
    const sy = 2.94 + i * 0.9;
    addCard(s, MX, sy, leftW, 0.8, {
      fill: PAL.cardSoft,
      border: PAL.border,
      leftBar: st.accent,
    });
    addPill(s, MX + 0.2, sy + 0.23, 0.54, 0.34, st.num, {
      fill: st.accent === PAL.green ? PAL.greenSoft : PAL.amberSoft,
      color: st.accent,
      fontFace: FONT_EN,
      fontSize: 13.5,
    });
    s.addText(st.title, {
      x: MX + 0.84,
      y: sy + 0.08,
      w: leftW - 1.0,
      h: 0.3,
      fontFace: FONT_ZH,
      fontSize: 15,
      bold: true,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(st.desc, {
      x: MX + 0.84,
      y: sy + 0.41,
      w: leftW - 1.0,
      h: 0.32,
      fontFace: FONT_ZH,
      fontSize: 13.5,
      color: PAL.muted,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
  });

  // Bottom R1 -> R2 quantitative KPIs
  const nyxKpis = [
    { num: "418→1,208", lbl: "召回 2 条教训", col: PAL.amberDeep, fill: PAL.amberSoft },
    { num: "13 / 13", lbl: "R2 首次零返工", col: PAL.green, fill: PAL.greenSoft },
    { num: "-35% 耗时", lbl: "26m→17m 提速", col: PAL.green, fill: PAL.greenSoft },
  ];
  const nkgap = 0.14;
  const nkw = (leftW - nkgap * 2) / 3;
  nyxKpis.forEach((k, i) => {
    const kx = MX + i * (nkw + nkgap);
    addCard(s, kx, 5.72, nkw, 1.02, {
      fill: k.fill,
      border: PAL.border,
      borderPt: 0.6,
    });
    s.addText(k.num, {
      x: kx + 0.04,
      y: 5.84,
      w: nkw - 0.08,
      h: 0.42,
      fontFace: FONT_EN,
      fontSize: 16.5,
      bold: true,
      color: k.col,
      align: "center",
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(k.lbl, {
      x: kx + 0.04,
      y: 6.3,
      w: nkw - 0.08,
      h: 0.34,
      fontFace: FONT_ZH,
      fontSize: 13,
      bold: true,
      color: PAL.text,
      align: "center",
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
  });

  // Right: Live Nyx Context Board screenshot
  addContainedImage(s, "nyx-context-v06.png", rightX, 1.46, rightW, 5.28, {
    frame: true,
    frameFill: PAL.cardSoft,
    pad: 0.1,
    caption: "实机：Nyx 上下文看板（偏好 · 交接 · 项目摘要 · 经验便签）",
    captionBold: true,
    captionColor: PAL.text,
  });
}

// ============================================================================
// P9 · 实战落地：真刀真枪落地：持续打磨同一款产品 BlackNote (1.2m)
// ============================================================================
{
  const s = newSlide(9);
  addHeader(s, 9, "08 · FLAGSHIP PROOF", "真刀真枪落地：持续打磨同一款产品 BlackNote v2");

  const leftW = 5.52;
  const rightX = MX + leftW + 0.33;
  const rightW = CW - leftW - 0.33;

  addCard(s, MX, 1.46, leftW, 0.96, {
    fill: PAL.amberSoft,
    border: PAL.amber,
    borderPt: 0.75,
  });
  s.addText("不做一次性演示玩具 —— 持续迭代同一款极简多图技术笔记社区", {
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
    { id: "多图", title: "多图瀑布流与双栏详情", desc: "7 张真实图文封面、轮播大灯箱与楼中楼评论" },
    { id: "并发", title: "自定义收藏夹与并发防冲突", desc: "分类管理一键收藏，双功能并行 484s 零冲突" },
    { id: "演进", title: "500 篇真图压测与跨轮回归", desc: "5 接口 P95 < 5ms，R2 复用教训零排版返工" },
  ];
  feats.forEach((f, i) => {
    const fy = 2.6 + i * 0.94;
    addCard(s, MX, fy, leftW, 0.82, {
      fill: PAL.cardSoft,
      border: PAL.border,
    });
    addPill(s, MX + 0.18, fy + 0.22, 0.78, 0.38, f.id, {
      fill: PAL.amber,
      color: PAL.bg,
      fontFace: FONT_ZH,
      fontSize: 13.5,
    });
    s.addText(f.title, {
      x: MX + 1.08,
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
      x: MX + 1.08,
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
    { num: "144/144", lbl: "自动化测试全绿", col: PAL.green, fill: PAL.greenSoft },
    { num: "772 RPS", lbl: "500 篇真图压测", col: PAL.amberDeep, fill: PAL.amberSoft },
    { num: "13 / 13", lbl: "R2 跨轮一次过", col: PAL.green, fill: PAL.greenSoft },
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
      x: kx + 0.06,
      y: 5.66,
      w: kw - 0.12,
      h: 0.54,
      fontFace: FONT_EN,
      fontSize: 21,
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

  addContainedImage(s, "blacknote-v2-live-v06.png", rightX, 1.46, rightW, 5.28, {
    frame: true,
    frameFill: PAL.cardSoft,
    pad: 0.1,
    caption: "实机（:3001）：BlackNote v2 多图社区（7 图封面 · 0 报错）",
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
        ["专注主战场", "精力全放在多项目隔离、调度与验货"],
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
    { num: "01", title: "四席对齐需求", desc: "Olympus Council B1 圆章议事挑刺收口", accent: PAL.amber },
    { num: "02", title: "单框隔离并行", desc: "Hermes 分车道 + Hephaestus 物理围栏", accent: PAL.amber },
    { num: "03", title: "独立防作弊验货", desc: "冷启动 Argus 减负收据 + Test-Diff 门禁", accent: PAL.green },
    { num: "04", title: "极简界面 + Nyx", desc: "L0 无边界聚焦，纯本地 Markdown 跨轮演进", accent: PAL.green },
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

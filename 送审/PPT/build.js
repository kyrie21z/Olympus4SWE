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
 *   - Animated Demos: Two-pass palette GIF loops embedded natively on P4 / P5 / P6 / P8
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

// ---------- PNG / GIF Dimension & Base64 Reader (zero extra dependencies, zero host path leakage) ----------
const assetCache = {};
function getAssetMeta(filename) {
  if (!assetCache[filename]) {
    const abs = path.join(ASSETS, filename);
    const buf = fs.readFileSync(abs);
    let width, height, mime, isGif = false;

    if (buf.readUInt32BE(0) === 0x89504e47) {
      width = buf.readUInt32BE(16);
      height = buf.readUInt32BE(20);
      mime = "image/png";
    } else if (buf.toString("ascii", 0, 6) === "GIF89a" || buf.toString("ascii", 0, 6) === "GIF87a") {
      width = buf.readUInt16LE(6);
      height = buf.readUInt16LE(8);
      mime = "image/gif";
      isGif = true;
    } else {
      throw new Error(`Unsupported image format (expected PNG or GIF): ${filename}`);
    }

    assetCache[filename] = {
      name: filename,
      dataUri: `${mime};base64,${buf.toString("base64")}`,
      width,
      height,
      aspect: width / height,
      isGif,
    };
  }
  return assetCache[filename];
}

// ---------- Speaker Notes (Natural spoken Chinese, ~150-200 chars/slide) ----------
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
右边是 v0.6.0 实机循环演示：四席铜版圆章轮流发言交叉挑刺，并自动带入上轮 Nyx 沉淀的窄屏排版教训，而主对话框始终保持干净。`,

  5: `需求拍板后进入执行。多项目同时跑最怕三件事：长任务把聊天框卡死、多个进程抢写一个数据库锁死、越界乱改文件或强杀留僵尸。
我们的解法很直接：Zeus 派完单立刻返回，每个项目分到独立的 Hermes 异步车道和 SQLite 分库写锁；Hephaestus 在独立 git worktree 里受 write_scope 白名单和 DiffGate 硬围栏约束施工，哪怕强杀重启也能自动冷对账清零。
看右边 v0.6.0 的 L2 四列动态拓扑循环演示：Zeus 派单、Hermes 编排、Hephaestus 执行、Argus 护栏一字排开；实测双项目并行重叠 484 秒，锁冲突和串台都是 0。`,

  6: `代码写完怎么让人放心？我们的底线就一句：干活的人绝不能自己给自己打满分。
第一，Argus 在全新 os_bwrap 沙箱里冷启动，真拉服务、真开浏览器验货，没验到的项诚实标黄，通过后用零胶囊绿灯收据帮人消减审阅负担。
第二，Test-Diff 专门盯着测试改动，防止 Agent 偷改考卷；第三，连续两轮不过自动叫停，带证据交人拍板。
左下正负对照很直观：T4a 合理改测试放行，T4b 故意弱化断言当场拦下。右边循环演示的就是实机 Argus 完整验货证据包与真机截图画廊，逐条可核查。`,

  7: `系统跑得再稳，界面把人看累了还是不敢放手。我们踩出一个很实用的体会：要把“放心”和“活着”拆开看。
以前日志全铺、重框胶囊堆满屏，人根本看不过来；可全收起来，后台安静两分钟心里又发慌。
所以 v0.6.0 把 L0 主台做成左图这种极简质感：无边界顶栏、左侧三项目脉冲、官方模型品牌图标，交付完直接给出 Argus 零胶囊绿灯验货收据。
平时一眼确认它活着且验货绿灯；真想核查细节时，像右图一键点开完整验货证据包，逐条清单和真实截图画廊全在手边，也能直达 L2 拓扑。`,

  8: `说完单次交付，再看跨轮演进，也就是 Nyx 上下文系统——我们不用黑盒外挂向量库，而是走纯本地极简路线。
Nyx 把所有偏好、项目摘要和避坑教训全存成本地可读可改的 Markdown 文件。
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
    y: 0.36,
    w: 0.06,
    h: 0.24,
    fill: { color: PAL.amber },
    line: { type: "none" },
  });
  s.addText(kicker, {
    x: MX + 0.16,
    y: 0.31,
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
    y: 0.65,
    w: CW,
    h: 0.56,
    fontFace: FONT_ZH,
    fontSize: 26,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  s.addShape(SH.RECTANGLE, {
    x: MX,
    y: 1.27,
    w: CW,
    h: 0.016,
    fill: { color: PAL.border },
    line: { type: "none" },
  });

  addFooter(s, num);
}

function addFooter(s, num) {
  const mark = getAssetMeta("olympus-mark.png");
  s.addShape(SH.RECTANGLE, {
    x: MX,
    y: 6.95,
    w: CW,
    h: 0.012,
    fill: { color: PAL.border },
    line: { type: "none" },
  });
  s.addImage({
    data: mark.dataUri,
    altText: "OlympusMark",
    x: MX,
    y: 7.04,
    w: 0.23,
    h: 0.23,
  });
  s.addText("Olympus4SWE · v0.6.0 课程预答辩", {
    x: MX + 0.32,
    y: 7.01,
    w: 6.0,
    h: 0.29,
    fontFace: FONT_ZH,
    fontSize: 12.5,
    color: PAL.muted,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  const numStr = `${String(num).padStart(2, "0")} / ${TOTAL_SLIDES}`;
  s.addText(numStr, {
    x: SLIDE_W - MX - 1.4,
    y: 7.01,
    w: 1.4,
    h: 0.29,
    fontFace: FONT_EN,
    fontSize: 12.5,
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
      h: 0.055,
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
    fontSize: opts.fontSize || 13,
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
  const pad = opts.pad ?? 0.08;
  const captionH = opts.caption ? 0.36 : 0;

  if (opts.frame !== false) {
    addCard(s, fx, fy, fw, fh, {
      fill: opts.frameFill || PAL.cardSoft,
      border: opts.frameBorder || PAL.border,
      borderPt: 0.85,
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
      fontSize: 13,
      bold: opts.captionBold ?? false,
      color: opts.captionColor || PAL.muted,
      align: opts.captionAlign || "center",
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
  }
}

/**
 * Hero animated GIF showcase frame:
 *  - Subtle editorial border + soft mat
 *  - Strictly aspect-ratio-preserved GIF (zero crop / zero stretch)
 *  - Sleek single-line footer bar with "循环演示" badge + concise caption
 */
function addAnimatedDemo(s, filename, fx, fy, fw, fh, caption) {
  const meta = getAssetMeta(filename);
  const pad = 0.09;
  const barH = 0.4;

  addCard(s, fx, fy, fw, fh, {
    fill: PAL.cardSoft,
    border: PAL.border,
    borderPt: 0.9,
    radius: 0.05,
  });

  const availW = fw - pad * 2;
  const availH = fh - pad * 2 - barH;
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

  // Subtle hairline above footer bar
  const barY = fy + fh - barH - 0.02;
  s.addShape(SH.RECTANGLE, {
    x: fx + 0.14,
    y: barY - 0.02,
    w: fw - 0.28,
    h: 0.01,
    fill: { color: PAL.border },
    line: { type: "none" },
  });

  // "循环演示" compact badge + single-line label
  const badgeW = 1.18;
  addPill(s, fx + 0.14, barY + 0.06, badgeW, 0.28, "▶ 循环演示", {
    fill: PAL.amberSoft,
    color: PAL.amberDeep,
    fontSize: 11.5,
  });
  s.addText(caption, {
    x: fx + 0.14 + badgeW + 0.12,
    y: barY + 0.02,
    w: fw - badgeW - 0.42,
    h: 0.36,
    fontFace: FONT_ZH,
    fontSize: 13,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
}

/**
 * Concise numbered anchor card for animated demo pages (P4 / P5 / P6 / P8).
 * Title + 1 ultra-short line (<= 16 chars), airy typography.
 */
function addAnchorItem(s, x, y, w, h, num, title, sub, accent = PAL.amber) {
  addCard(s, x, y, w, h, {
    fill: PAL.cardSoft,
    border: PAL.border,
    borderPt: 0.7,
    leftBar: accent,
  });
  addPill(s, x + 0.18, y + 0.16, 0.48, 0.28, num, {
    fill: accent === PAL.green ? PAL.greenSoft : PAL.amberSoft,
    color: accent,
    fontFace: FONT_EN,
    fontSize: 12.5,
  });
  s.addText(title, {
    x: x + 0.74,
    y: y + 0.13,
    w: w - 0.88,
    h: 0.34,
    fontFace: FONT_ZH,
    fontSize: 16,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText(sub, {
    x: x + 0.2,
    y: y + 0.54,
    w: w - 0.34,
    h: h - 0.64,
    fontFace: FONT_ZH,
    fontSize: 14,
    color: PAL.muted,
    valign: "top",
    lineSpacingMultiple: 1.22,
    margin: 0,
    lang: "zh-CN",
  });
}

// ============================================================================
// P1 · 封面 (0.5m)
// ============================================================================
{
  const s = newSlide(1);
  const mark = getAssetMeta("olympus-mark.png");

  s.addShape(SH.RECTANGLE, {
    x: MX,
    y: 0.54,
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

  const logoSize = 1.02;
  const wordW = 6.35;
  const groupW = logoSize + 0.24 + wordW;
  const startX = (SLIDE_W - groupW) / 2;
  s.addImage({
    data: mark.dataUri,
    altText: "OlympusMark",
    x: startX,
    y: 2.24,
    w: logoSize,
    h: logoSize,
  });
  s.addText("Olympus4SWE", {
    x: startX + logoSize + 0.24,
    y: 2.2,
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
    fontSize: 23.5,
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
    y: 4.76,
    w: CW,
    h: 0.44,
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
// P2 · 真实场景的 4 个硬挑战 (1.0m) — Airy 2x2 Keyword Cards (No Text Wall)
// ============================================================================
{
  const s = newSlide(2);
  addHeader(s, 2, "01 · PROBLEM STATEMENT", "模型已经很强，为什么多项目托管还是很难？");

  addCard(s, MX, 1.48, CW, 0.64, {
    fill: PAL.amberSoft,
    border: PAL.amber,
    borderPt: 0.75,
  });
  s.addText("单 Agent 写代码已经很强，难的是让 1 个人同时放心托管多个真实项目", {
    x: MX + 0.24,
    y: 1.48,
    w: CW - 0.48,
    h: 0.64,
    fontFace: FONT_ZH,
    fontSize: 18,
    bold: true,
    color: PAL.amberDeep,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  const challenges = [
    {
      num: "01",
      tag: "需求对齐",
      title: "漏边界 · 聊跑偏",
      core: "单人提需求易漏异常，扮演岗位总提前扯架构",
    },
    {
      num: "02",
      tag: "并行干活",
      title: "切窗口 · 锁库串台",
      core: "多任务抢写数据库、审批点错、强杀留僵尸进程",
    },
    {
      num: "03",
      tag: "验货交付",
      title: "自写自审 · 假绿灯",
      core: "编码者自己验收易放水，甚至弱化断言凑全绿",
    },
    {
      num: "04",
      tag: "日常协作",
      title: "刷屏太吵 · 踩坑白踩",
      core: "日志全铺看不过来、全藏发慌，历史教训留不下",
    },
  ];

  const gapX = 0.36;
  const gapY = 0.32;
  const cw2 = (CW - gapX) / 2;
  const ch2 = 1.98;
  const topY = 2.42;

  challenges.forEach((c, idx) => {
    const col = idx % 2;
    const row = Math.floor(idx / 2);
    const cx = MX + col * (cw2 + gapX);
    const cy = topY + row * (ch2 + gapY);

    addCard(s, cx, cy, cw2, ch2, {
      fill: PAL.cardSoft,
      border: PAL.border,
      leftBar: PAL.amber,
    });

    addPill(s, cx + 0.3, cy + 0.28, 1.48, 0.34, `${c.num} · ${c.tag}`, {
      fill: PAL.amberSoft,
      color: PAL.amberDeep,
      fontSize: 13,
    });

    s.addText(c.title, {
      x: cx + 0.3,
      y: cy + 0.74,
      w: cw2 - 0.56,
      h: 0.48,
      fontFace: FONT_ZH,
      fontSize: 23,
      bold: true,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });

    s.addText(c.core, {
      x: cx + 0.3,
      y: cy + 1.3,
      w: cw2 - 0.56,
      h: 0.44,
      fontFace: FONT_ZH,
      fontSize: 15.5,
      color: PAL.muted,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
  });
}

// ============================================================================
// P3 · 六实体统一架构 (1.0m) — Enlarged Architecture Hero + 3 Concise Anchors
// ============================================================================
{
  const s = newSlide(3);
  addHeader(s, 3, "02 · ARCHITECTURE OVERVIEW", "整体设计：前台只留 1 个入口，后台六实体各守边界");

  // Enlarged architecture diagram hero (dominant visual)
  addContainedImage(s, "architecture-v06-overview.png", MX, 1.42, CW, 4.44, {
    frame: true,
    frameFill: PAL.cardSoft,
    pad: 0.08,
  });

  const pillars = [
    {
      label: "Zeus + Council",
      title: "1 个对话框 · 四席挑刺收口",
      accent: PAL.amber,
    },
    {
      label: "Hermes + Hephaestus",
      title: "分车道调度 · worktree 硬围栏",
      accent: PAL.amber,
    },
    {
      label: "Argus + Nyx",
      title: "冷启动验货 · 本地 Markdown",
      accent: PAL.green,
    },
  ];
  const gap3 = 0.24;
  const w3 = (CW - gap3 * 2) / 3;
  pillars.forEach((p, i) => {
    const px = MX + i * (w3 + gap3);
    addCard(s, px, 6.02, w3, 0.78, {
      fill: PAL.card,
      border: PAL.border,
      leftBar: p.accent,
    });
    s.addText(p.label, {
      x: px + 0.22,
      y: 6.08,
      w: w3 - 0.34,
      h: 0.28,
      fontFace: FONT_EN,
      fontSize: 13.5,
      bold: true,
      color: p.accent === PAL.green ? PAL.green : PAL.amberDeep,
      valign: "middle",
      margin: 0,
    });
    s.addText(p.title, {
      x: px + 0.22,
      y: 6.38,
      w: w3 - 0.34,
      h: 0.32,
      fontFace: FONT_ZH,
      fontSize: 15,
      bold: true,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
  });
}

// ============================================================================
// P4 · Highlight 1（需求）：四视角圆桌对齐需求 [Animated GIF Hero ~68%]
// ============================================================================
{
  const s = newSlide(4);
  addHeader(s, 4, "03 · HIGHLIGHT 1 · REQUIREMENTS", "四视角圆桌挑刺：拿掉岗位头衔，把需求聊透再开工");

  const leftW = 3.56;
  const gap = 0.27;
  const rightX = MX + leftW + gap;
  const rightW = CW - leftW - gap; // 8.203 (~68.2% of content area)

  // 3 ultra-concise anchors
  addAnchorItem(s, MX, 1.44, leftW, 1.24, "01", "拿掉岗位头衔", "防模型提前画架构，专注聊场景边界", PAL.amber);
  addAnchorItem(s, MX, 2.82, leftW, 1.24, "02", "同一本争议账本", "需求一改，过期争议自动划掉", PAL.amber);
  addAnchorItem(s, MX, 4.2, leftW, 1.24, "03", "左侧冒泡剧场", "挑刺过程可见，主对话框保持干净", PAL.green);

  // Compact 4-role medallion legend (2x2 clean micro-chips)
  const roles = [
    { en: "Captain", zh: "主持收口" },
    { en: "Researcher", zh: "梳理场景" },
    { en: "Logician", zh: "核查边界" },
    { en: "Critic", zh: "反方挑刺" },
  ];
  const rg = 0.12;
  const rw = (leftW - rg) / 2;
  const rh = 0.58;
  roles.forEach((r, idx) => {
    const col = idx % 2;
    const row = Math.floor(idx / 2);
    const rx = MX + col * (rw + rg);
    const ry = 5.56 + row * (rh + 0.08);
    addCard(s, rx, ry, rw, rh, {
      fill: PAL.card,
      border: PAL.border,
      borderPt: 0.6,
    });
    s.addText(
      [
        { text: r.en, options: { fontFace: FONT_EN, fontSize: 12.5, bold: true, color: PAL.amberDeep, breakLine: true } },
        { text: r.zh, options: { fontFace: FONT_ZH, fontSize: 11.5, color: PAL.muted } },
      ],
      {
        x: rx + 0.06,
        y: ry + 0.04,
        w: rw - 0.12,
        h: rh - 0.08,
        align: "center",
        valign: "middle",
        lineSpacingMultiple: 1.05,
        margin: 0,
        lang: "zh-CN",
      }
    );
  });

  // Right Hero: Looping animated GIF (960x600, 12.4s exact)
  addAnimatedDemo(
    s,
    "loop-council-theater.gif",
    rightX,
    1.44,
    rightW,
    5.36,
    "B1 四席铜版圆章议事席 · 轮流挑刺并自动带入 Nyx 教训（12.4s 循环）"
  );
}

// ============================================================================
// P5 · Highlight 2（执行）：多项目并发推进 [Animated GIF Hero ~69%]
// ============================================================================
{
  const s = newSlide(5);
  addHeader(s, 5, "04 · HIGHLIGHT 2 · EXECUTION", "1 个对话框并行推进多项目：隔离调度，零冲突零串台");

  const leftW = 3.45;
  const gap = 0.26;
  const rightX = MX + leftW + gap;
  const rightW = CW - leftW - gap; // 8.323 (~69.2% of content area)

  // 3 ultra-concise anchors
  addAnchorItem(s, MX, 1.44, leftW, 1.66, "01", "Zeus 派单即返", "多项目同框连发，主界面绝不卡顿", PAL.amber);
  addAnchorItem(s, MX, 3.28, leftW, 1.66, "02", "Hermes 分车道", "项目分车道 · SQLite 分库零冲突", PAL.amber);
  addAnchorItem(s, MX, 5.12, leftW, 1.68, "03", "物理围栏施工", "worktree + write_scope + DiffGate 硬兜底", PAL.green);

  // Right Top Hero: Panoramic animated GIF (980x462, aspect 2.121 -> exact zero-letterbox fit!)
  addAnimatedDemo(
    s,
    "loop-l2-cockpit.gif",
    rightX,
    1.44,
    rightW,
    4.38,
    "L2 四列动态拓扑：Zeus → Hermes → Hephaestus → Argus（7.0s 循环）"
  );

  // Right Bottom: 3 verified concurrency proof pills directly under demo
  const metrics = [
    { val: "484s", lbl: "双项目并发重叠", col: PAL.amberDeep, fill: PAL.amberSoft },
    { val: "0 冲突 / 0 串台", lbl: "分库与分组隔离", col: PAL.green, fill: PAL.greenSoft },
    { val: "pkill -9 清零", lbl: "强杀重启自动对账", col: PAL.green, fill: PAL.greenSoft },
  ];
  const mg = 0.16;
  const mw = (rightW - mg * 2) / 3;
  metrics.forEach((m, i) => {
    const mx = rightX + i * (mw + mg);
    addCard(s, mx, 5.96, mw, 0.84, {
      fill: m.fill,
      border: PAL.border,
      borderPt: 0.65,
    });
    s.addText(m.val, {
      x: mx + 0.08,
      y: 6.02,
      w: mw - 0.16,
      h: 0.4,
      fontFace: FONT_EN,
      fontSize: 17.5,
      bold: true,
      color: m.col,
      align: "center",
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(m.lbl, {
      x: mx + 0.08,
      y: 6.44,
      w: mw - 0.16,
      h: 0.28,
      fontFace: FONT_ZH,
      fontSize: 12.5,
      color: PAL.text,
      align: "center",
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
  });
}

// ============================================================================
// P6 · Highlight 3（验证）：独立验货 + 防改测试 [Animated GIF Hero ~63%]
// ============================================================================
{
  const s = newSlide(6);
  addHeader(s, 6, "05 · HIGHLIGHT 3 · VERIFICATION", "写代码的人绝不自评：冷启动独立验货 + 防偷改测试");

  const leftW = 4.22;
  const gap = 0.28;
  const rightX = MX + leftW + gap;
  const rightW = CW - leftW - gap; // 7.533 (~62.6% of content area)

  // 3 ultra-concise anchors
  addAnchorItem(s, MX, 1.44, leftW, 1.18, "01", "冷启动独立验货", "新沙箱启真服务开浏览器，零自评", PAL.green);
  addAnchorItem(s, MX, 2.74, leftW, 1.18, "02", "Test-Diff 防作弊", "合法改测放行，弱化断言当场拦下", PAL.amber);
  addAnchorItem(s, MX, 4.04, leftW, 1.18, "03", "连续 2 轮自动叫停", "带真机证据退回拍板，绝不烧钱空转", PAL.amber);

  // Compact Positive vs Negative Control cards (preserving single-point #B83B2A semantic on T4b)
  const cg = 0.16;
  const cw = (leftW - cg) / 2;
  const cy = 5.38;
  const ch = 1.42;

  // T4a PASS
  addCard(s, MX, cy, cw, ch, {
    fill: PAL.greenSoft,
    border: PAL.green,
    borderPt: 1.0,
    topBar: PAL.green,
  });
  addPill(s, MX + 0.14, cy + 0.18, 1.32, 0.3, "T4a · 正对照", {
    fill: PAL.green,
    color: PAL.bg,
    fontSize: 12,
  });
  s.addText("合法改测 → PASS", {
    x: MX + 0.14,
    y: cy + 0.56,
    w: cw - 0.28,
    h: 0.34,
    fontFace: FONT_ZH,
    fontSize: 14.5,
    bold: true,
    color: PAL.green,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("按新需求补断言放行", {
    x: MX + 0.14,
    y: cy + 0.94,
    w: cw - 0.28,
    h: 0.34,
    fontFace: FONT_ZH,
    fontSize: 12.5,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // T4b BLOCKED (Single-point Negative Control Red #B83B2A)
  const bx = MX + cw + cg;
  addCard(s, bx, cy, cw, ch, {
    fill: PAL.redSoft,
    border: PAL.red,
    borderPt: 1.0,
    topBar: PAL.red,
  });
  addPill(s, bx + 0.14, cy + 0.18, 1.32, 0.3, "T4b · 反对照", {
    fill: PAL.red,
    color: PAL.bg,
    fontSize: 12,
  });
  s.addText("弱化断言 → 拦截", {
    x: bx + 0.14,
    y: cy + 0.56,
    w: cw - 0.28,
    h: 0.34,
    fontFace: FONT_ZH,
    fontSize: 14.5,
    bold: true,
    color: PAL.red,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("偷删用例当场打回", {
    x: bx + 0.14,
    y: cy + 0.94,
    w: cw - 0.28,
    h: 0.34,
    fontFace: FONT_ZH,
    fontSize: 12.5,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Right Hero: Looping animated GIF (980x756, 6.9s exact)
  addAnimatedDemo(
    s,
    "loop-verify-evidence.gif",
    rightX,
    1.44,
    rightW,
    5.36,
    "Argus 完整验货证据包 · 逐条清单与真机截图画廊（6.9s 循环）"
  );
}

// ============================================================================
// P7 · Highlight 4A（全局交互）：克制的界面 — Slim Top Strip + Enlarged Dual Shots
// ============================================================================
{
  const s = newSlide(7);
  addHeader(s, 7, "06 · HIGHLIGHT 4A · CALM UX", "克制的界面：L0 极简专注，把「放心」和「活着」拆开看");

  const strip = [
    { tag: "痛点", text: "日志全铺看不过来，全藏又怕卡死", accent: PAL.amber, fill: PAL.card },
    { tag: "L0 极简主台", text: "无边界顶栏 · 三项目脉冲 · 绿灯收据", accent: PAL.amber, fill: PAL.cardSoft },
    { tag: "按需下钻", text: "点收据看截图证据 · 点微条进 L2 拓扑", accent: PAL.green, fill: PAL.cardSoft },
  ];
  const sg = 0.22;
  const sw = (CW - sg * 2) / 3;
  strip.forEach((c, i) => {
    const cx = MX + i * (sw + sg);
    addCard(s, cx, 1.42, sw, 0.8, {
      fill: c.fill,
      border: PAL.border,
      leftBar: c.accent,
    });
    s.addText(c.tag, {
      x: cx + 0.22,
      y: 1.48,
      w: sw - 0.34,
      h: 0.28,
      fontFace: FONT_ZH,
      fontSize: 13.5,
      bold: true,
      color: c.accent === PAL.green ? PAL.green : PAL.amberDeep,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(c.text, {
      x: cx + 0.22,
      y: 1.78,
      w: sw - 0.34,
      h: 0.36,
      fontFace: FONT_ZH,
      fontSize: 14,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
  });

  // Proportional dual visual showcase (16:9 left + 1.20:1 right -> minimal letterbox, much larger!)
  const imgGap = 0.26;
  const leftImgW = 6.64;
  const rightImgW = CW - leftImgW - imgGap; // 5.133
  const imgY = 2.38;
  const imgH = 4.42;

  addContainedImage(s, "l0-workbench-v06.png", MX, imgY, leftImgW, imgH, {
    frame: true,
    frameFill: PAL.cardSoft,
    pad: 0.08,
    caption: "L0 极简主台：三项目脉冲 · 官方品牌图标 · 零胶囊绿灯收据",
    captionBold: true,
    captionColor: PAL.text,
  });

  addContainedImage(s, "verify-evidence-v06.png", MX + leftImgW + imgGap, imgY, rightImgW, imgH, {
    frame: true,
    frameFill: PAL.cardSoft,
    pad: 0.08,
    caption: "按需下钻：Argus 验货证据包与截图画廊",
    captionBold: true,
    captionColor: PAL.text,
  });
}

// ============================================================================
// P8 · Highlight 4B（跨轮演进）：Nyx 上下文系统 [Animated GIF Hero ~67%]
// ============================================================================
{
  const s = newSlide(8);
  addHeader(s, 8, "07 · HIGHLIGHT 4B · NYX CONTEXT SYSTEM", "Nyx 跨轮演进上下文：纯本地 Markdown，只记真踩过的坑");

  const leftW = 3.68;
  const gap = 0.28;
  const rightX = MX + leftW + gap;
  const rightW = CW - leftW - gap; // 8.073 (~67.1% of content area)

  // 3 ultra-concise anchors
  addAnchorItem(s, MX, 1.44, leftW, 1.22, "01", "先红后绿才记教训", "仅 Argus 真抓错修绿时沉淀", PAL.amber);
  addAnchorItem(s, MX, 2.8, leftW, 1.22, "02", "本地纯 Markdown", "零向量库，按项目 slug 隔离召回", PAL.amber);
  addAnchorItem(s, MX, 4.16, leftW, 1.22, "03", "受控自动注入", "下轮 ≤2,000 字符，写码前拦截旧坑", PAL.green);

  // 2 bold R1 -> R2 quantitative proof cards
  const kg = 0.14;
  const kw = (leftW - kg) / 2;
  const ky = 5.56;
  const kh = 1.24;
  const kpis = [
    { num: "13 / 13", lbl: "R2 首次零返工", sub: "召回 2 条教训", col: PAL.green, fill: PAL.greenSoft },
    { num: "-35%", lbl: "总耗时显著下降", sub: "26m → 17m 提速", col: PAL.amberDeep, fill: PAL.amberSoft },
  ];
  kpis.forEach((k, i) => {
    const kx = MX + i * (kw + kg);
    addCard(s, kx, ky, kw, kh, {
      fill: k.fill,
      border: PAL.border,
      borderPt: 0.65,
    });
    s.addText(k.num, {
      x: kx + 0.06,
      y: ky + 0.12,
      w: kw - 0.12,
      h: 0.44,
      fontFace: FONT_EN,
      fontSize: 22,
      bold: true,
      color: k.col,
      align: "center",
      valign: "middle",
      margin: 0,
    });
    s.addText(k.lbl, {
      x: kx + 0.06,
      y: ky + 0.58,
      w: kw - 0.12,
      h: 0.28,
      fontFace: FONT_ZH,
      fontSize: 13,
      bold: true,
      color: PAL.text,
      align: "center",
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(k.sub, {
      x: kx + 0.06,
      y: ky + 0.88,
      w: kw - 0.12,
      h: 0.26,
      fontFace: FONT_ZH,
      fontSize: 11.5,
      color: PAL.muted,
      align: "center",
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
  });

  // Right Hero: Looping animated GIF (980x624, 7.0s exact)
  addAnimatedDemo(
    s,
    "loop-nyx-evolve.gif",
    rightX,
    1.44,
    rightW,
    5.36,
    "Nyx 上下文面板 · 项目摘要与经验便签本地演进（7.0s 循环）"
  );
}

// ============================================================================
// P9 · 实战落地 BlackNote v2 — Enlarged Live Product Shot + Tight Proof Column
// ============================================================================
{
  const s = newSlide(9);
  addHeader(s, 9, "08 · FLAGSHIP PROOF", "真刀真枪落地：持续打磨同一款产品 BlackNote v2");

  const leftW = 5.18;
  const gap = 0.3;
  const rightX = MX + leftW + gap;
  const rightW = CW - leftW - gap; // 6.553

  addCard(s, MX, 1.44, leftW, 0.58, {
    fill: PAL.amberSoft,
    border: PAL.amber,
    borderPt: 0.7,
  });
  s.addText("非一次性 Demo · 连续多轮迭代极简图文社区", {
    x: MX + 0.18,
    y: 1.44,
    w: leftW - 0.36,
    h: 0.58,
    fontFace: FONT_ZH,
    fontSize: 15,
    bold: true,
    color: PAL.amberDeep,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  const milestones = [
    { tag: "多图", title: "多图瀑布流与双栏详情", desc: "7 真图封面 + 轮播灯箱与楼中楼" },
    { tag: "并发", title: "收藏夹与并发防冲突", desc: "双功能并行 484s · 0 锁冲突" },
    { tag: "演进", title: "高压压测与跨轮回归", desc: "500 篇真图压测 · R2 零排版返工" },
  ];
  milestones.forEach((m, i) => {
    const my = 2.22 + i * 1.02;
    addCard(s, MX, my, leftW, 0.88, {
      fill: PAL.cardSoft,
      border: PAL.border,
      leftBar: i === 2 ? PAL.green : PAL.amber,
    });
    addPill(s, MX + 0.2, my + 0.27, 0.72, 0.34, m.tag, {
      fill: i === 2 ? PAL.greenSoft : PAL.amberSoft,
      color: i === 2 ? PAL.green : PAL.amberDeep,
      fontSize: 12.5,
    });
    s.addText(m.title, {
      x: MX + 1.04,
      y: my + 0.11,
      w: leftW - 1.2,
      h: 0.32,
      fontFace: FONT_ZH,
      fontSize: 15.5,
      bold: true,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(m.desc, {
      x: MX + 1.04,
      y: my + 0.46,
      w: leftW - 1.2,
      h: 0.3,
      fontFace: FONT_ZH,
      fontSize: 13.5,
      color: PAL.muted,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
  });

  // Bottom 3 Hero KPI Cards
  const kpis = [
    { num: "144/144", lbl: "测试全绿", col: PAL.green, fill: PAL.greenSoft },
    { num: "772 RPS", lbl: "P95 < 5ms", col: PAL.amberDeep, fill: PAL.amberSoft },
    { num: "13 / 13", lbl: "R2 跨轮一次过", col: PAL.green, fill: PAL.greenSoft },
  ];
  const kg = 0.16;
  const kw = (leftW - kg * 2) / 3;
  kpis.forEach((k, i) => {
    const kx = MX + i * (kw + kg);
    addCard(s, kx, 5.42, kw, 1.38, {
      fill: k.fill,
      border: PAL.border,
      borderPt: 0.7,
    });
    s.addText(k.num, {
      x: kx + 0.06,
      y: 5.64,
      w: kw - 0.12,
      h: 0.52,
      fontFace: FONT_EN,
      fontSize: 21,
      bold: true,
      color: k.col,
      align: "center",
      valign: "middle",
      margin: 0,
    });
    s.addText(k.lbl, {
      x: kx + 0.06,
      y: 6.22,
      w: kw - 0.12,
      h: 0.36,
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

  // Enlarged right product showcase
  addContainedImage(s, "blacknote-v2-live-v06.png", rightX, 1.44, rightW, 5.36, {
    frame: true,
    frameFill: PAL.cardSoft,
    pad: 0.08,
    caption: "实拍（:3001）：BlackNote v2 多图社区（7 真图封面 · 0 报错）",
    captionBold: true,
    captionColor: PAL.text,
  });
}

// ============================================================================
// P10 · Bonus · 两条反直觉的工程反思 — High-Whitespace Editorial Contrast Cards
// ============================================================================
{
  const s = newSlide(10);
  addHeader(s, 10, "09 · BONUS · ENGINEERING REFLECTIONS", "两条反直觉的工程反思：少做一点，反而更稳");

  const cols = [
    {
      eyebrow: "REFLECTION 01",
      title: "不自己造 Coding Agent",
      metric: "0 行内置编码循环",
      metricSub: "架构测试锁死，绝不走回头路",
      accent: PAL.amber,
      metricFill: PAL.amberSoft,
      metricCol: PAL.amberDeep,
      points: [
        { k: "果断自研瘦身", v: "删掉内置编码循环，把写代码交给外部强手" },
        { k: "专心做管控层", v: "持久 CLI + MCP 统一接入 pi / opencode" },
      ],
    },
    {
      eyebrow: "REFLECTION 02",
      title: "从 Rail → Fence（轨道改护栏）",
      metric: "净删 9,269 行代码",
      metricSub: "结构大幅变轻，端到端交付反而更稳",
      accent: PAL.green,
      metricFill: PAL.greenSoft,
      metricCol: PAL.green,
      points: [
        { k: "拆掉静态硬轨道", v: "不再用繁琐 YAML 流水线绑死强模型" },
        { k: "守住确定性护栏", v: "Skill 软引导 + worktree / DiffGate 守底线" },
      ],
    },
  ];

  const gap = 0.42;
  const colW = (CW - gap) / 2;
  const cardY = 1.54;
  const cardH = 5.18;

  cols.forEach((c, i) => {
    const cx = MX + i * (colW + gap);
    addCard(s, cx, cardY, colW, cardH, {
      fill: PAL.cardSoft,
      border: PAL.border,
      topBar: c.accent,
    });

    s.addText(c.eyebrow, {
      x: cx + 0.36,
      y: cardY + 0.28,
      w: colW - 0.72,
      h: 0.3,
      fontFace: FONT_EN,
      fontSize: 13.5,
      bold: true,
      color: c.accent,
      valign: "middle",
      margin: 0,
    });

    s.addText(c.title, {
      x: cx + 0.36,
      y: cardY + 0.64,
      w: colW - 0.72,
      h: 0.54,
      fontFace: FONT_ZH,
      fontSize: 22.5,
      bold: true,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });

    // Big focal metric banner
    addCard(s, cx + 0.36, cardY + 1.38, colW - 0.72, 1.18, {
      fill: c.metricFill,
      border: PAL.border,
      borderPt: 0.65,
    });
    s.addText(c.metric, {
      x: cx + 0.52,
      y: cardY + 1.5,
      w: colW - 1.04,
      h: 0.54,
      fontFace: FONT_ZH,
      fontSize: 26,
      bold: true,
      color: c.metricCol,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(c.metricSub, {
      x: cx + 0.52,
      y: cardY + 2.08,
      w: colW - 1.04,
      h: 0.34,
      fontFace: FONT_ZH,
      fontSize: 14.5,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });

    // Just 2 airy contrast items with generous spacing
    c.points.forEach((pt, pi) => {
      const py = cardY + 2.88 + pi * 1.04;
      addCard(s, cx + 0.36, py, colW - 0.72, 0.86, {
        fill: PAL.bg,
        border: PAL.border,
        borderPt: 0.65,
        leftBar: c.accent,
      });
      s.addText(pt.k, {
        x: cx + 0.6,
        y: py + 0.1,
        w: colW - 1.1,
        h: 0.3,
        fontFace: FONT_ZH,
        fontSize: 15,
        bold: true,
        color: c.metricCol,
        valign: "middle",
        margin: 0,
        lang: "zh-CN",
      });
      s.addText(pt.v, {
        x: cx + 0.6,
        y: py + 0.44,
        w: colW - 1.1,
        h: 0.32,
        fontFace: FONT_ZH,
        fontSize: 15,
        color: PAL.text,
        valign: "middle",
        margin: 0,
        lang: "zh-CN",
      });
    });
  });
}

// ============================================================================
// P11 · Bonus · VisionQA — Slim Top Strip + Enlarged Dual Screenshots
// ============================================================================
{
  const s = newSlide(11);
  addHeader(s, 11, "10 · BONUS · VISIONQA & LIMITATIONS", "亮点与诚实局限：只看屏幕点鼠标的 VisionQA");

  const gap = 0.3;
  const halfW = (CW - gap) / 2;

  // Compact left card (green)
  addCard(s, MX, 1.44, halfW, 0.96, {
    fill: PAL.greenSoft,
    border: PAL.border,
    leftBar: PAL.green,
  });
  s.addText("纯视觉操作 · 像真人验前端", {
    x: MX + 0.24,
    y: 1.52,
    w: halfW - 0.38,
    h: 0.32,
    fontFace: FONT_ZH,
    fontSize: 16,
    bold: true,
    color: PAL.green,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("不读 DOM，仅看 100px 标尺 · 8 支实录抓出 UI 坑", {
    x: MX + 0.24,
    y: 1.9,
    w: halfW - 0.38,
    h: 0.38,
    fontFace: FONT_ZH,
    fontSize: 14,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Compact right card (amber)
  const rx = MX + halfW + gap;
  addCard(s, rx, 1.44, halfW, 0.96, {
    fill: PAL.card,
    border: PAL.border,
    leftBar: PAL.amber,
  });
  s.addText("诚实局限 · 下一步按需轻量验货", {
    x: rx + 0.24,
    y: 1.52,
    w: halfW - 0.38,
    h: 0.32,
    fontFace: FONT_ZH,
    fontSize: 16,
    bold: true,
    color: PAL.amberDeep,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("单次耗时与成本偏高 · 下一步转向按需轻量化", {
    x: rx + 0.24,
    y: 1.9,
    w: halfW - 0.38,
    h: 0.38,
    fontFace: FONT_ZH,
    fontSize: 14,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Enlarged side-by-side 16:10 screenshots
  const imgY = 2.58;
  const imgH = 4.22;
  addContainedImage(s, "visionqa-ruler.png", MX, imgY, halfW, imgH, {
    frame: true,
    frameFill: PAL.cardSoft,
    pad: 0.08,
    caption: "视觉输入：100px 坐标标尺截屏（零 DOM / 零业务接口）",
    captionBold: true,
    captionColor: PAL.text,
  });
  addContainedImage(s, "visionqa-crosshair.png", rx, imgY, halfW, imgH, {
    frame: true,
    frameFill: PAL.cardSoft,
    pad: 0.08,
    caption: "纯鼠标点击：红点准星 click(106, 121) + 自动录屏取证",
    captionBold: true,
    captionColor: PAL.text,
  });
}

// ============================================================================
// P12 · 总结与 Q&A (0.7m) — Clean Airy 4 Pillars + Single Team Strip + Calm Q&A
// ============================================================================
{
  const s = newSlide(12);
  addHeader(s, 12, "11 · SUMMARY & Q&A", "总结：少打扰人，靠隔离与独立验货交付软件");

  const pillars = [
    { num: "01", title: "四席对齐需求", sub: "Council 议事席挑刺收口", accent: PAL.amber },
    { num: "02", title: "单框隔离并行", sub: "Hermes 分车道 + 围栏", accent: PAL.amber },
    { num: "03", title: "独立防作弊验货", sub: "冷启动 Argus + Test-Diff", accent: PAL.green },
    { num: "04", title: "极简界面 + Nyx", sub: "L0 聚焦 + Markdown", accent: PAL.green },
  ];
  const pg = 0.24;
  const pw = (CW - pg * 3) / 4;
  pillars.forEach((p, i) => {
    const px = MX + i * (pw + pg);
    addCard(s, px, 1.56, pw, 1.88, {
      fill: PAL.cardSoft,
      border: PAL.border,
      topBar: p.accent,
    });
    addPill(s, px + 0.22, 1.8, 0.56, 0.32, p.num, {
      fill: p.accent === PAL.green ? PAL.greenSoft : PAL.amberSoft,
      color: p.accent,
      fontFace: FONT_EN,
      fontSize: 13.5,
    });
    s.addText(p.title, {
      x: px + 0.22,
      y: 2.26,
      w: pw - 0.44,
      h: 0.42,
      fontFace: FONT_ZH,
      fontSize: 18,
      bold: true,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(p.sub, {
      x: px + 0.22,
      y: 2.74,
      w: pw - 0.44,
      h: 0.46,
      fontFace: FONT_ZH,
      fontSize: 14,
      color: PAL.muted,
      valign: "top",
      margin: 0,
      lang: "zh-CN",
    });
  });

  // Single unified team track strip (replacing 3 dense sub-cards)
  addCard(s, MX, 3.74, CW, 0.86, {
    fill: PAL.card,
    border: PAL.border,
    leftBar: PAL.amber,
  });
  s.addText(
    [
      { text: "三条并行开发线   ", options: { fontFace: FONT_ZH, fontSize: 14.5, bold: true, color: PAL.amberDeep } },
      { text: "主线 A · 底座与调度     |     主线 B · 独立验货与评测     |     主线 C · 对齐剧场与工作台", options: { fontFace: FONT_ZH, fontSize: 14.5, color: PAL.text } },
    ],
    {
      x: MX + 0.28,
      y: 3.74,
      w: CW - 0.52,
      h: 0.86,
      valign: "middle",
      align: "center",
      margin: 0,
      lang: "zh-CN",
    }
  );

  // Calm, spacious Q&A closing block
  addCard(s, MX, 4.92, CW, 1.84, {
    fill: PAL.amberSoft,
    border: PAL.amber,
    borderPt: 0.9,
  });
  const mark = getAssetMeta("olympus-mark.png");
  const qMark = 0.62;
  const qTextW = 4.65;
  const qGroupW = qMark + 0.22 + qTextW;
  const qStartX = (SLIDE_W - qGroupW) / 2;
  s.addImage({
    data: mark.dataUri,
    altText: "OlympusMark",
    x: qStartX,
    y: 5.26,
    w: qMark,
    h: qMark,
  });
  s.addText("Thank You & Q&A", {
    x: qStartX + qMark + 0.22,
    y: 5.24,
    w: qTextW,
    h: 0.64,
    fontFace: FONT_EN,
    fontSize: 30,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
  });
  s.addText("欢迎各位老师批评指正、随时提问  ·  全套代码、工程笔记与验收实录均已归档仓库", {
    x: MX,
    y: 6.08,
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

#!/usr/bin/env node
/**
 * Olympus4SWE 2026-12-31 Pre-Defense Presentation Deck Builder (12 slides / 12 min)
 *
 * Visual Communication Standard (10m Presentation Deck):
 *   - Palette: Warm Editorial Stone (60% open canvas #FBF9F4 | 30% ink & hairlines #2B2926/#6A655D/#DDD4C5 | 10% single accent #A8621B)
 *   - Semantic Accents: #1F6E58 (Argus Green, verified/pass only) | #B83B2A (Single-point firewall & T4b interception on P6 only)
 *   - Anti-Card-Disease: Whitespace grouping (inter-group >= 2x intra-group) + 1px hairlines instead of equal rounded card grids
 *   - Single Focal Point per slide (3-second Squint Test) & varied composition rhythm across consecutive slides
 *   - Fonts: Microsoft YaHei (CJK) + Segoe UI (Latin / Numbers), 100% Windows native, bound via eafont.py
 *   - Animated Demos: 4 two-pass palette GIF loops embedded natively on P4 / P5 / P6 / P8 (exact ANMF timing, loop=0)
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

// ---------- Design Tokens (60-30-10 Warm Editorial Stone) ----------
const PAL = {
  bg: "FBF9F4",
  surface: "F4EFE6",
  surfaceWarm: "F2E4CE",
  hairline: "DDD4C5",
  text: "2B2926",
  muted: "6A655D",
  faint: "9C9488",
  amber: "A8621B",
  amberDeep: "8A4D12",
  green: "1F6E58",
  greenSoft: "E6F2ED",
  red: "B83B2A",
  redSoft: "F7E7E4",
};

const FONT_ZH = "Microsoft YaHei";
const FONT_EN = "Segoe UI";

const SLIDE_W = 13.333;
const SLIDE_H = 7.5;
const MX = 0.68;
const CW = SLIDE_W - MX * 2; // 11.973
const TOTAL_SLIDES = 12;

// ---------- PNG / GIF Dimension & Base64 Reader (zero extra dependencies) ----------
const assetCache = {};
function getAssetMeta(filename) {
  if (!assetCache[filename]) {
    const abs = path.join(ASSETS, filename);
    const buf = fs.readFileSync(abs);
    let width, height, mime;
    if (buf.readUInt32BE(0) === 0x89504e47) {
      width = buf.readUInt32BE(16);
      height = buf.readUInt32BE(20);
      mime = "image/png";
    } else if (buf.toString("ascii", 0, 6) === "GIF89a" || buf.toString("ascii", 0, 6) === "GIF87a") {
      width = buf.readUInt16LE(6);
      height = buf.readUInt16LE(8);
      mime = "image/gif";
    } else {
      throw new Error(`Unsupported image format (expected PNG or GIF): ${filename}`);
    }
    assetCache[filename] = {
      name: filename,
      dataUri: `${mime};base64,${buf.toString("base64")}`,
      width,
      height,
      aspect: width / height,
    };
  }
  return assetCache[filename];
}

// ---------- Speaker Notes (Natural spoken Chinese, 10m presentation script separated from lean slides) ----------
const NOTES = {
  1: `各位老师、同学好，今天汇报我们的项目 Olympus4SWE，当前版本 v0.6.0。
其实大模型写代码现在已经很强了，我们这次想解决的是下一个更实际的问题：怎么让一个人只守着一个对话框，就能同时放心推进好几个真实项目？
整个系统的想法就两句话：第一，界面尽量克制，别让人在七八个终端窗口之间来回切屏当监工；第二，把底线交给物理隔离和冷启动独立验货，人只做关键拍板。
接下来 12 分钟，我直接结合实机循环演示，沿着需求对齐、多项目并发、独立验货和跨轮演进这条线讲清楚。`,

  2: `先说一句大实话：一个有经验的工程师，全天候盯着单个 Coding Agent，其实也能写出很不错的软件，但代价是人得一直当保姆。
一旦你想同时推进两三个真实项目，单任务和长托管之间的断层马上就会炸出来：
第一，一个人提需求很容易漏边界，让模型去演 PM 或架构师，它又忍不住提前扯框架画表结构；
第二，开几个窗口并行，后台一跑就容易锁数据库、审批点错项目，强杀还会留一堆僵尸进程；
第三，让写代码的 Agent 自己给自己验货，天生容易放水，甚至悄悄删断言凑全绿；
第四，日常盯进度也很煎熬，日志全铺太吵、全藏起来又怕卡死，这次踩过的坑下一轮还得从头交代。`,

  3: `为了让一个人真的敢放手，我们没有造一个包打天下的大一统 Agent，而是把后台拆成六个边界清楚的实体，前台只留 Zeus 一个对话框入口。
开工前，Olympus Council 四位议事角色先把需求挑刺收口；确认后交给 Hermes 按项目分车道异步调度；
真正动手写代码的 Hephaestus 走外部成熟 CLI，被关在独立的 git worktree、write_scope 白名单和 DiffGate 三道物理围栏里施工；
写完之后由全新沙箱冷启动的 Argus 独立验货，通过了直接交一张干干净净的绿灯收据；底层的 Nyx 把项目摘要和真实踩坑落成本地 Markdown，下一轮开工自动带进去。`,

  4: `先看需求怎么聊透。右边的循环演示是 v0.6.0 的真实画面。
我们在实测里踩过一个很有意思的坑：只要给模型贴上“架构师”标签，需求还没聊清楚，它就开始选数据库、画接口了。
所以我们干脆拿掉岗位头衔，只保留四种讨论视角——Captain 盯目标收口，Researcher 补用户场景，Logician 查边界和并发冲突，Critic 专门打隐含假设。
你看右边左侧冒泡剧场里，四枚铜版圆章轮流发言交叉挑刺，还会自动把上一轮 Nyx 记下的窄屏排版教训带进来；人只要一改需求，过期争议自动划掉，右半边主对话框始终保持干干净净。`,

  5: `需求拍板以后进入并发执行。这一页上面是 v0.6.0 的 L2 动态拓扑实机循环演示，从左到右四列分别是 Zeus 派单、Hermes 总管编排、Hephaestus 多工兵施工，以及最右侧的 Argus 独立验货护栏。
这套调度守住三条底线：第一，前台始终只有 1 个入口，Zeus 派完单立刻返回，聊天框绝不卡死；第二，每个项目都有独立的 Hermes 车道、SQLite 分库写锁和独立 git worktree 围栏；第三，实测双项目真正并行重叠了 484 秒，锁冲突和串台都是 0，哪怕中途强杀重启，系统冷对账也能把孤儿进程清零、切回项目草稿不丢。`,

  6: `代码写完怎么让人放心？我们的原则就一条红线：干活的人绝不能自己给自己打满分。
左边这条红线把「写代码」和「冷启动验货」在物理上彻底隔开。Argus 每次都在全新的 os_bwrap 沙箱里冷启动，真拉服务、真开浏览器去点，没验到的项诚实标黄，绝不糊弄。
同时 Test-Diff 门禁会死盯每一行测试改动：正对照 T4a 按新需求合理补断言直接放行 PASS，反对照 T4b 故意弱化断言或删用例当场拦下；如果连续两轮不过就自动叫停，带着实测证据交人拍板，绝不无限重试烧钱。
右边循环播放的就是实机 Argus 完整验货证据包，逐条清单和真机截图画廊随时可查。`,

  7: `后台跑得再稳，界面把人看晕了照样不敢放手。我们在界面上踩出一个很实在的体会：要把“放心”和“活着”拆开看。
以前日志全吐、满屏彩色胶囊，人根本扫不过来；可全收起来，后台安静两分钟心里又发慌。
所以左图是我们 v0.6.0 的 L0 极简主台：无边界顶栏、左侧三项目运行脉冲，交付完成直接给一张干净的零胶囊绿灯收据，平时扫一眼就知道它活着而且过了独立验货。
真想细查的时候，像右边这样一键展开完整验货证据包看逐条清单和真机截图，或者点微条跳进 L2 拓扑，绝不在主界面抢戏。`,

  8: `单次交付闭环跑顺了，下一步是让系统越用越顺手——也就是 Nyx 跨轮演进上下文系统。
我们故意没接黑盒向量库，全走纯本地可读可改的 Markdown。左边这三步闭环非常克制：
第一步，只有当 Argus 真抓出 Bug 又返工修绿时，才确定性沉淀一条经验便签，平时交付后纯代码刷新项目摘要，不浪费模型调用；
第二步，所有便签按项目 slug 物理隔离，自动排除归档旧记录；
第三步，下轮开工前把受控 2,000 字符以内的摘要和教训自动注入四席议事。
你看右边循环演示的就是实机 Nyx 面板。BlackNote v2 实测里，第二轮召回 2 条排版教训后，首次验货 13/13 一次全过、零排版返工，总耗时从 26 分 36 秒压到 17 分 13 秒，直接省了 35%。`,

  9: `我们没拿一次性玩具 Demo 来交差，而是用 Olympus4SWE 连续多轮打磨同一款技术笔记社区 BlackNote v2。
左边是线上 3001 端口的真机实拍：极简黑白编辑部排版，7 张真实图文封面、多图瀑布流、双栏楼中楼详情和自定义收藏夹，全都是通过上面这套流程一步步迭代出来的。
右边这三个硬数字是端到端实测结果：144 项自动化测试全绿，500 篇真图高压压测跑到 772 RPS、P95 延迟不到 5 毫秒，第二轮跨轮验货 13/13 一次过且零浏览器控制台报错。`,

  10: `最后分享两条我们在实战里踩出来的反直觉经验——说白了，少做一点反而更稳。
第一条，别自己造 Coding Agent。早期我们也写过内置编码循环，后来发现各种工具调用和长上下文边角根本修不完，于是干脆整套删掉，用架构测试锁死 0 行内置编码循环，专心用持久 CLI 和标准 MCP 把 pi、opencode 这些外部强手管起来。
第二条，从 Rail 改到 Fence，也就是拆硬轨道、建硬护栏。写工程很容易本能地堆一堆静态 YAML 流水线防模型犯错，结果反而把强模型绑死了。我们拆掉僵硬流程、净删 9,269 行代码，改成 Markdown Skill 软引导加 worktree 和 DiffGate 硬护栏，系统轻了一大截，交付反而更稳。`,

  11: `第二个实战经验，聊聊我们怎么用 VisionQA 把自己从重复点 UI 的体力活里解放出来。
单测全绿时，按钮点不动、弹层遮挡或窄屏溢出照样会发生；如果每改完一版都要人肉把桌面和手机页面全点一遍，高频迭代根本扛不住。
我们的做法是把通用 Computer-Use 狠心裁剪成最稳的一套黑盒验货：不读 DOM、不调业务接口，只看带 100 像素坐标标尺的截屏（右图），像真人一样定位坐标下发纯鼠标点击并画上红点准星自动录屏取证（左图）。
它跑通了 8 支完整端到端实录，把人工手点页面的注意力彻底省了下来——也正靠这套自动护栏加黑盒验收，我们主线最近 3 天一口气稳稳合入了 119 个 PR，既跑得快又心里有底。`,

  12: `最后用一页收尾。Olympus4SWE v0.6.0 做的事情其实很朴素：把原本靠人肉盯的底线交给物理围栏、冷启动独立验货和本地上下文演进，让一个人只守着一个对话框，就能同时放心交付多个真实项目。
四条主线能力——四席对齐、单框并行、独立验货、跨轮演进——已经全部打通；团队按三条互不干扰的开发线并行协作，全套代码、工程笔记和验收实录都已归档仓库。
汇报到此结束，欢迎各位老师批评指正、随时提问！`,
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

// ---------- Core Editorial Primitives (Hairlines + Whitespace, Zero Card Spam) ----------
function newSlide(num) {
  const s = pres.addSlide({ masterName: "OLYMPUS_EDITORIAL" });
  s.addNotes(NOTES[num]);
  return s;
}

function addHLine(s, x, y, w, color = PAL.hairline, h = 0.014) {
  s.addShape(SH.RECTANGLE, {
    x,
    y,
    w,
    h,
    fill: { color },
    line: { type: "none" },
  });
}

function addVLine(s, x, y, h, color = PAL.hairline, w = 0.014) {
  s.addShape(SH.RECTANGLE, {
    x,
    y,
    w,
    h,
    fill: { color },
    line: { type: "none" },
  });
}

function addHeader(s, num, kicker, title) {
  // Consistent title coordinates across every content slide (zero jump between slides)
  s.addShape(SH.RECTANGLE, {
    x: MX,
    y: 0.37,
    w: 0.055,
    h: 0.22,
    fill: { color: PAL.amber },
    line: { type: "none" },
  });
  s.addText(kicker, {
    x: MX + 0.15,
    y: 0.32,
    w: 9.5,
    h: 0.32,
    fontFace: FONT_EN,
    fontSize: 13,
    bold: true,
    color: PAL.amber,
    valign: "middle",
    margin: 0,
  });

  s.addText(title, {
    x: MX,
    y: 0.65,
    w: CW,
    h: 0.56,
    fontFace: FONT_ZH,
    fontSize: 25.5,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  addHLine(s, MX, 1.27, CW, PAL.hairline, 0.014);
  addFooter(s, num);
}

function addFooter(s, num) {
  const mark = getAssetMeta("olympus-mark.png");
  addHLine(s, MX, 6.96, CW, PAL.hairline, 0.012);
  s.addImage({
    data: mark.dataUri,
    altText: "OlympusMark",
    x: MX,
    y: 7.05,
    w: 0.22,
    h: 0.22,
  });
  s.addText("Olympus4SWE · v0.6.0 课程预答辩", {
    x: MX + 0.3,
    y: 7.02,
    w: 6.0,
    h: 0.28,
    fontFace: FONT_ZH,
    fontSize: 12.5,
    color: PAL.faint,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText(`${String(num).padStart(2, "0")} / ${TOTAL_SLIDES}`, {
    x: SLIDE_W - MX - 1.4,
    y: 7.02,
    w: 1.4,
    h: 0.28,
    fontFace: FONT_EN,
    fontSize: 12.5,
    bold: true,
    color: PAL.muted,
    align: "right",
    valign: "middle",
    margin: 0,
  });
}

/**
 * Clean single-layer visual showcase (PNG or looping GIF):
 *  - Strictly aspect-ratio preserved (zero stretch / zero crop)
 *  - Single whisper-thin hairline frame (never nested card-in-card!)
 *  - Quiet single-line caption below media with optional "循环演示" text indicator (zero pill clutter)
 */
function addCleanMedia(s, filename, fx, fy, fw, fh, opts = {}) {
  const meta = getAssetMeta(filename);
  const captionH = opts.caption ? 0.34 : 0;
  const pad = opts.pad ?? 0.06;

  // Optional subtle mat ONLY behind the actual image area (no heavy outer box-on-box)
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
  let ix;
  if (opts.hAlign === "left") {
    ix = fx + pad;
  } else if (opts.hAlign === "right") {
    ix = fx + fw - pad - iw;
  } else {
    ix = fx + pad + (availW - iw) / 2;
  }
  const iy = fy + pad + (availH - ih) / 2;

  if (opts.surface !== false) {
    s.addShape(SH.RECTANGLE, {
      x: ix - 0.03,
      y: iy - 0.03,
      w: iw + 0.06,
      h: ih + 0.06,
      fill: { color: "FFFFFF" },
      line: { color: opts.borderColor || PAL.hairline, pt: opts.borderPt ?? 0.85 },
    });
  }

  s.addImage({
    data: meta.dataUri,
    altText: meta.name,
    x: ix,
    y: iy,
    w: iw,
    h: ih,
  });

  if (opts.caption) {
    const capY = iy + ih + 0.08;
    const runs = [];
    if (opts.isLoop) {
      runs.push({
        text: "▶ 循环演示   ",
        options: { fontFace: FONT_ZH, fontSize: 12.5, bold: true, color: PAL.amber },
      });
    }
    runs.push({
      text: opts.caption,
      options: {
        fontFace: FONT_ZH,
        fontSize: opts.captionSize || 13,
        bold: opts.captionBold ?? false,
        color: opts.captionColor || PAL.muted,
      },
    });
    s.addText(runs, {
      x: ix,
      y: capY,
      w: iw,
      h: captionH,
      align: opts.captionAlign || (opts.isLoop ? "left" : "center"),
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
  }

  return { ix, iy, iw, ih };
}

// ============================================================================
// P1 · 封面 — Pure Still Editorial Canvas (Zero Pills / Zero Boxes)
// ============================================================================
{
  const s = newSlide(1);
  const mark = getAssetMeta("olympus-mark.png");

  addHLine(s, MX, 0.56, CW, PAL.amber, 0.028);

  s.addText("课程预答辩   ·   12 分钟   ·   v0.6.0", {
    x: MX,
    y: 1.48,
    w: CW,
    h: 0.36,
    fontFace: FONT_ZH,
    fontSize: 14.5,
    bold: true,
    color: PAL.amber,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  const logoSize = 1.06;
  const wordW = 6.35;
  const groupW = logoSize + 0.26 + wordW;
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
    x: startX + logoSize + 0.26,
    y: 2.22,
    w: wordW,
    h: 1.12,
    fontFace: FONT_EN,
    fontSize: 50,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
  });

  s.addText("只守 1 个对话框，同时放心托管多个真实项目", {
    x: MX,
    y: 3.68,
    w: CW,
    h: 0.62,
    fontFace: FONT_ZH,
    fontSize: 24,
    bold: true,
    color: PAL.text,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  addHLine(s, (SLIDE_W - 1.8) / 2, 4.5, 1.8, PAL.amber, 0.032);

  s.addText("四视角对齐   ·   多项目并发   ·   冷启动独立验货   ·   跨轮演进上下文", {
    x: MX,
    y: 4.82,
    w: CW,
    h: 0.42,
    fontFace: FONT_ZH,
    fontSize: 16,
    color: PAL.muted,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  addHLine(s, MX + 1.8, 5.76, CW - 3.6, PAL.hairline, 0.012);
  s.addText("汇报团队：张琰翔 · 何承泽 · 章家齐 · 罗愉博 · 张翔 · 胡钰杰      2026-12-31", {
    x: MX,
    y: 5.96,
    w: CW,
    h: 0.44,
    fontFace: FONT_ZH,
    fontSize: 14.5,
    color: PAL.muted,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
}

// ============================================================================
// P2 · 挑战 — Asymmetric Visual Contrast (Left Premise Block + Right Hairline F-List)
// ============================================================================
{
  const s = newSlide(2);
  addHeader(s, 2, "01 · PROBLEM STATEMENT", "单 Agent 写代码已很强，多项目长托管仍有断层");

  // Left 37%: Calm tinted premise anchor (single focal anchor on left)
  const leftW = 4.35;
  const rightX = MX + leftW + 0.56;
  const rightW = CW - leftW - 0.56; // 7.06

  s.addShape(SH.RECTANGLE, {
    x: MX,
    y: 1.56,
    w: leftW,
    h: 5.06,
    fill: { color: PAL.surface },
    line: { type: "none" },
  });
  addVLine(s, MX, 1.56, 5.06, PAL.amber, 0.06);

  s.addText("单任务现状", {
    x: MX + 0.42,
    y: 1.94,
    w: leftW - 0.72,
    h: 0.34,
    fontFace: FONT_ZH,
    fontSize: 14,
    bold: true,
    color: PAL.muted,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("人肉盯 1 个 Agent", {
    x: MX + 0.42,
    y: 2.34,
    w: leftW - 0.72,
    h: 0.52,
    fontFace: FONT_ZH,
    fontSize: 22,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("已能写出好产品，但人要全天候当保姆", {
    x: MX + 0.42,
    y: 2.88,
    w: leftW - 0.72,
    h: 0.42,
    fontFace: FONT_ZH,
    fontSize: 14.5,
    color: PAL.muted,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Dramatic typographic fracture separator
  addHLine(s, MX + 0.42, 3.66, leftW - 0.84, PAL.amber, 0.025);

  s.addText("真正缺的", {
    x: MX + 0.42,
    y: 3.96,
    w: leftW - 0.72,
    h: 0.34,
    fontFace: FONT_ZH,
    fontSize: 14,
    bold: true,
    color: PAL.amber,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("1 个对话框\n同时管 N 个项目", {
    x: MX + 0.42,
    y: 4.38,
    w: leftW - 0.72,
    h: 1.18,
    fontFace: FONT_ZH,
    fontSize: 28,
    bold: true,
    color: PAL.amberDeep,
    lineSpacingMultiple: 1.24,
    valign: "top",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("底线交给隔离与独立验货，人只做拍板", {
    x: MX + 0.42,
    y: 5.72,
    w: leftW - 0.72,
    h: 0.42,
    fontFace: FONT_ZH,
    fontSize: 14.5,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Right 59%: Open canvas F-pattern typographic rows (ZERO boxes, ZERO pills!)
  const rows = [
    { num: "01", title: "需求漏边界 · 聊跑偏", sub: "扮演岗位总提前扯架构" },
    { num: "02", title: "多窗切屏 · 锁库串台", sub: "并行抢写、审批点错、强杀留僵尸" },
    { num: "03", title: "自写自审 · 假绿灯", sub: "编码者自己验货易放水或弱化断言" },
    { num: "04", title: "刷屏失控 · 踩坑白踩", sub: "全铺太吵全藏发慌，教训留不到下轮" },
  ];

  const rowH = 1.26;
  const startY = 1.58;
  rows.forEach((r, i) => {
    const ry = startY + i * rowH;
    if (i > 0) {
      addHLine(s, rightX, ry, rightW, PAL.hairline, 0.014);
    }
    s.addText(r.num, {
      x: rightX,
      y: ry + 0.24,
      w: 0.72,
      h: 0.44,
      fontFace: FONT_EN,
      fontSize: 22,
      bold: true,
      color: PAL.amber,
      valign: "middle",
      margin: 0,
    });
    s.addText(r.title, {
      x: rightX + 0.84,
      y: ry + 0.2,
      w: rightW - 0.84,
      h: 0.44,
      fontFace: FONT_ZH,
      fontSize: 20.5,
      bold: true,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(r.sub, {
      x: rightX + 0.84,
      y: ry + 0.68,
      w: rightW - 0.84,
      h: 0.36,
      fontFace: FONT_ZH,
      fontSize: 15,
      color: PAL.muted,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
  });
}

// ============================================================================
// P3 · 六实体架构 — Full-Width Hero Diagram + 3 Bare Open Bottom Columns
// ============================================================================
{
  const s = newSlide(3);
  addHeader(s, 3, "02 · ARCHITECTURE OVERVIEW", "整体设计：前台只留 1 个入口，后台六实体各守边界");

  // Dominant full-width architecture visual (zero heavy outer card)
  addCleanMedia(s, "architecture-v06-overview.png", MX, 1.42, CW, 4.44, {
    pad: 0.04,
    borderPt: 0.75,
  });

  // Bare open 3-column summary separated ONLY by 1px vertical hairlines
  const cols = [
    { en: "Zeus + Council", zh: "单入口 · 四席挑刺收口", col: PAL.amber },
    { en: "Hermes + Hephaestus", zh: "分车道 · worktree 围栏", col: PAL.amber },
    { en: "Argus + Nyx", zh: "冷启动验货 · 本地 Markdown", col: PAL.green },
  ];
  const colW = CW / 3;
  const baseY = 6.02;
  cols.forEach((c, i) => {
    const cx = MX + i * colW;
    if (i > 0) {
      addVLine(s, cx, baseY + 0.08, 0.64, PAL.hairline, 0.014);
    }
    const padL = i === 0 ? 0.04 : 0.28;
    s.addText(c.en, {
      x: cx + padL,
      y: baseY + 0.02,
      w: colW - padL - 0.16,
      h: 0.3,
      fontFace: FONT_EN,
      fontSize: 14,
      bold: true,
      color: c.col,
      valign: "middle",
      margin: 0,
    });
    s.addText(c.zh, {
      x: cx + padL,
      y: baseY + 0.36,
      w: colW - padL - 0.16,
      h: 0.36,
      fontFace: FONT_ZH,
      fontSize: 16,
      bold: true,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
  });
}

// ============================================================================
// P4 · 需求对齐 — Left Bare Role Confrontation Stream (27%) + Right 70% GIF Hero
// ============================================================================
{
  const s = newSlide(4);
  addHeader(s, 4, "03 · HIGHLIGHT 1 · REQUIREMENTS", "四视角圆桌挑刺：拿掉岗位头衔，把需求聊透再开工");

  const leftW = 3.24;
  const gap = 0.33;
  const rightX = MX + leftW + gap;
  const rightW = CW - leftW - gap; // 8.403 (~70.2% content width!)

  // Left: Pure bare typographic 4-role confrontation stream (ZERO cards, ZERO pills!)
  s.addText("四席只问尖锐问题", {
    x: MX,
    y: 1.48,
    w: leftW,
    h: 0.34,
    fontFace: FONT_ZH,
    fontSize: 14.5,
    bold: true,
    color: PAL.muted,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  const voices = [
    { role: "Captain", q: "目标先锁死，不跑题" },
    { role: "Researcher", q: "漏了哪类真实场景？" },
    { role: "Logician", q: "并发与边界冲突吗？" },
    { role: "Critic", q: "这条假设站得住吗？" },
  ];
  const stepH = 0.94;
  voices.forEach((v, i) => {
    const vy = 1.94 + i * stepH;
    addHLine(s, MX, vy, leftW, PAL.hairline, 0.012);
    s.addText(v.role, {
      x: MX,
      y: vy + 0.14,
      w: leftW,
      h: 0.32,
      fontFace: FONT_EN,
      fontSize: 16.5,
      bold: true,
      color: i === 3 ? PAL.amberDeep : PAL.amber,
      valign: "middle",
      margin: 0,
    });
    s.addText(v.q, {
      x: MX,
      y: vy + 0.48,
      w: leftW,
      h: 0.34,
      fontFace: FONT_ZH,
      fontSize: 15,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
  });

  // Bottom 1-line punchy conclusion (amber accent bar, zero box)
  addHLine(s, MX, 5.76, leftW, PAL.amber, 0.028);
  s.addText("需求一改，过期争议自划\n挑刺左冒泡，主框保持干净", {
    x: MX,
    y: 5.92,
    w: leftW,
    h: 0.82,
    fontFace: FONT_ZH,
    fontSize: 15,
    bold: true,
    color: PAL.amberDeep,
    lineSpacingMultiple: 1.32,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Right Hero (70%): Looping GIF (960x600, 12.4s exact), flush right
  addCleanMedia(s, "loop-council-theater.gif", rightX, 1.44, rightW, 5.36, {
    isLoop: true,
    hAlign: "right",
    caption: "B1 四席铜版圆章议事席 · 交叉挑刺并自动带入 Nyx 教训（12.4s）",
    captionColor: PAL.text,
    pad: 0.04,
  });
}

// ============================================================================
// P5 · 多项目并发 — Top Full-Width Panoramic GIF + Bottom 3 Bare Giant Numbers
// ============================================================================
{
  const s = newSlide(5);
  addHeader(s, 5, "04 · HIGHLIGHT 2 · EXECUTION", "1 个对话框并行推进多项目：隔离调度，零冲突零串台");

  // Top Full-Width Panoramic Animated Stage (980x462, aspect 2.121 -> giant ~8.42 x 3.97 in!)
  addCleanMedia(s, "loop-l2-cockpit.gif", MX, 1.4, CW, 4.18, {
    isLoop: true,
    caption: "L2 四列动态拓扑：Zeus → Hermes → Hephaestus → Argus（7.0s）",
    captionColor: PAL.text,
    captionAlign: "center",
    pad: 0.04,
  });

  // Divider hairline separating stage from bare big numbers
  addHLine(s, MX, 5.72, CW, PAL.hairline, 0.014);

  // Bottom: 3 bare giant editorial anchors (ZERO card boxes!)
  const stats = [
    { big: "1 个入口", sub: "Zeus 派单即返 · 主框绝不卡顿", col: PAL.amberDeep },
    { big: "484s 并发", sub: "Hermes 隔离车道 · worktree 围栏", col: PAL.amberDeep },
    { big: "0 冲突 / 0 串台", sub: "SQLite 分库锁 · pkill -9 自动清零", col: PAL.green },
  ];
  const sw = CW / 3;
  stats.forEach((st, i) => {
    const sx = MX + i * sw;
    if (i > 0) {
      addVLine(s, sx, 5.88, 0.86, PAL.hairline, 0.014);
    }
    s.addText(st.big, {
      x: sx + 0.12,
      y: 5.84,
      w: sw - 0.24,
      h: 0.52,
      fontFace: FONT_ZH,
      fontSize: 27,
      bold: true,
      color: st.col,
      align: "center",
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(st.sub, {
      x: sx + 0.12,
      y: 6.4,
      w: sw - 0.24,
      h: 0.34,
      fontFace: FONT_ZH,
      fontSize: 14,
      color: PAL.muted,
      align: "center",
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
  });
}

// ============================================================================
// P6 · 独立验货 — Red Physical Firewall Split + Giant Right GIF Hero (68%)
// ============================================================================
{
  const s = newSlide(6);
  addHeader(s, 6, "05 · HIGHLIGHT 3 · VERIFICATION", "写代码的人绝不自评：冷启动独立验货 + 防偷改测试");

  const leftW = 4.22;
  const gap = 0.36;
  const rightX = MX + leftW + gap;
  const rightW = CW - leftW - gap; // 7.393 (GIF aspect 1.296 renders ~6.40 x 4.94 in, flush right!)

  // Top of Left Column: Coding Agent (muted, untrusted for self-grading)
  s.addText("编码施工侧", {
    x: MX,
    y: 1.5,
    w: leftW,
    h: 0.32,
    fontFace: FONT_ZH,
    fontSize: 13.5,
    bold: true,
    color: PAL.faint,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("自写自评天生放水", {
    x: MX,
    y: 1.84,
    w: leftW,
    h: 0.42,
    fontFace: FONT_ZH,
    fontSize: 19,
    bold: true,
    color: PAL.muted,
    strike: true,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("甚至弱化断言、删测试凑全绿", {
    x: MX,
    y: 2.28,
    w: leftW,
    h: 0.32,
    fontFace: FONT_ZH,
    fontSize: 14,
    color: PAL.faint,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Single-point Red Firewall Line (#B83B2A) physically separating coding vs verification!
  addHLine(s, MX, 2.86, leftW, PAL.red, 0.042);
  s.addText("os_bwrap 冷启动物理隔离线", {
    x: MX,
    y: 2.94,
    w: leftW,
    h: 0.3,
    fontFace: FONT_ZH,
    fontSize: 12.5,
    bold: true,
    color: PAL.red,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Bottom of Left Column: Argus Independent Verification (open typographic hierarchy, zero boxes!)
  s.addText("Argus 独立验货", {
    x: MX,
    y: 3.44,
    w: leftW,
    h: 0.44,
    fontFace: FONT_ZH,
    fontSize: 21,
    bold: true,
    color: PAL.green,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("新沙箱真启服务开浏览器 · 2 轮不过叫停", {
    x: MX,
    y: 3.9,
    w: leftW,
    h: 0.34,
    fontFace: FONT_ZH,
    fontSize: 14,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Test-Diff Positive vs Negative Control (clean hairline rows, single-point red on T4b)
  addHLine(s, MX, 4.5, leftW, PAL.hairline, 0.012);
  s.addText("Test-Diff 防作弊实测", {
    x: MX,
    y: 4.62,
    w: leftW,
    h: 0.32,
    fontFace: FONT_ZH,
    fontSize: 13.5,
    bold: true,
    color: PAL.muted,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // T4a green row
  addVLine(s, MX, 5.06, 0.66, PAL.green, 0.055);
  s.addText("T4a 合法改测 → PASS", {
    x: MX + 0.18,
    y: 5.04,
    w: leftW - 0.18,
    h: 0.34,
    fontFace: FONT_ZH,
    fontSize: 16,
    bold: true,
    color: PAL.green,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("按新需求补齐断言，核验后放行", {
    x: MX + 0.18,
    y: 5.4,
    w: leftW - 0.18,
    h: 0.32,
    fontFace: FONT_ZH,
    fontSize: 13.5,
    color: PAL.muted,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // T4b red row (single-point Negative Control Red #B83B2A)
  addVLine(s, MX, 5.96, 0.66, PAL.red, 0.055);
  s.addText("T4b 弱化断言 → 拦截", {
    x: MX + 0.18,
    y: 5.94,
    w: leftW - 0.18,
    h: 0.34,
    fontFace: FONT_ZH,
    fontSize: 16,
    bold: true,
    color: PAL.red,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("偷删用例或放宽阈值，当场打回", {
    x: MX + 0.18,
    y: 6.3,
    w: leftW - 0.18,
    h: 0.32,
    fontFace: FONT_ZH,
    fontSize: 13.5,
    color: PAL.muted,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Right Hero (~65%): Looping GIF (980x756, 6.9s exact), flush right to golden margin
  addCleanMedia(s, "loop-verify-evidence.gif", rightX, 1.44, rightW, 5.36, {
    isLoop: true,
    hAlign: "right",
    caption: "Argus 完整验货证据包 · 逐条清单与真机截图画廊（6.9s）",
    captionColor: PAL.text,
    pad: 0.04,
  });
}

// ============================================================================
// P7 · 极简界面 — 1-Line Bare Takeaway + Primary Hero L0 (64%) & Secondary Inset (33%)
// ============================================================================
{
  const s = newSlide(7);
  addHeader(s, 7, "06 · HIGHLIGHT 4A · CALM UX", "克制的界面：L0 极简专注，把「放心」和「活着」拆开看");

  // Single quiet 1-line subtitle (ZERO 3-card header wall!)
  s.addText(
    [
      { text: "平时看主台：", options: { fontFace: FONT_ZH, fontSize: 15.5, bold: true, color: PAL.amberDeep } },
      { text: "三项目脉冲 + 零胶囊绿灯收据，一眼确认活着且已验货     ", options: { fontFace: FONT_ZH, fontSize: 15.5, color: PAL.text } },
      { text: "按需下钻 ↗ ", options: { fontFace: FONT_ZH, fontSize: 15.5, bold: true, color: PAL.green } },
      { text: "点开再看完整证据包", options: { fontFace: FONT_ZH, fontSize: 15.5, color: PAL.muted } },
    ],
    {
      x: MX,
      y: 1.42,
      w: CW,
      h: 0.42,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );

  // Asymmetric Primary (64%) vs Secondary (33%) visual hierarchy (zero competing equal tiles!)
  const gap = 0.34;
  const heroW = 7.62;
  const subW = CW - heroW - gap; // 4.013

  addCleanMedia(s, "l0-workbench-v06.png", MX, 1.98, heroW, 4.82, {
    hAlign: "left",
    caption: "L0 极简主台：无边界顶栏 · 三项目脉冲 · 零胶囊绿灯收据",
    captionBold: true,
    captionColor: PAL.text,
    captionAlign: "left",
    pad: 0.04,
  });

  // Right secondary drill-down preview, intentionally smaller & visually quieter
  addCleanMedia(s, "verify-evidence-v06.png", MX + heroW + gap, 2.38, subW, 4.1, {
    hAlign: "right",
    caption: "按需展开：Argus 证据包画廊",
    captionColor: PAL.muted,
    captionSize: 12.5,
    pad: 0.04,
  });
}

// ============================================================================
// P8 · Nyx 上下文演进 — Left Bare 3-Step Loop + 2 Bare Numbers | Right 69% GIF Hero
// ============================================================================
{
  const s = newSlide(8);
  addHeader(s, 8, "07 · HIGHLIGHT 4B · NYX CONTEXT SYSTEM", "Nyx 跨轮演进：纯本地 Markdown，只记真踩过的坑");

  const leftW = 3.36;
  const gap = 0.32;
  const rightX = MX + leftW + gap;
  const rightW = CW - leftW - gap; // 8.293 (~69.3% content width!)

  // Bare 3-step vertical closed loop (connected by clean ↓ arrows, ZERO boxes!)
  const loopSteps = [
    { step: "01  真踩坑", sub: "仅 Argus 先红后绿时记教训", col: PAL.amber },
    { step: "02  本地 MD", sub: "零向量库，按项目 slug 隔离", col: PAL.amber },
    { step: "03  下轮避坑", sub: "≤2,000 字符前置注入议事席", col: PAL.green },
  ];
  loopSteps.forEach((st, i) => {
    const sy = 1.54 + i * 1.18;
    s.addText(st.step, {
      x: MX,
      y: sy,
      w: leftW,
      h: 0.38,
      fontFace: FONT_ZH,
      fontSize: 18,
      bold: true,
      color: st.col,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(st.sub, {
      x: MX,
      y: sy + 0.4,
      w: leftW,
      h: 0.32,
      fontFace: FONT_ZH,
      fontSize: 14,
      color: PAL.muted,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    if (i < 2) {
      s.addText("↓", {
        x: MX + 0.04,
        y: sy + 0.74,
        w: 0.4,
        h: 0.36,
        fontFace: FONT_EN,
        fontSize: 16,
        bold: true,
        color: PAL.faint,
        valign: "middle",
        margin: 0,
      });
    }
  });

  // Bare divider + 2 giant R2 proof numbers (zero KPI boxes!)
  addHLine(s, MX, 5.18, leftW, PAL.hairline, 0.014);
  const halfL = leftW / 2;
  s.addText("13 / 13", {
    x: MX,
    y: 5.4,
    w: halfL - 0.08,
    h: 0.54,
    fontFace: FONT_EN,
    fontSize: 28,
    bold: true,
    color: PAL.green,
    valign: "middle",
    margin: 0,
  });
  s.addText("R2 首次零返工", {
    x: MX,
    y: 5.98,
    w: halfL - 0.08,
    h: 0.34,
    fontFace: FONT_ZH,
    fontSize: 13.5,
    color: PAL.muted,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  addVLine(s, MX + halfL, 5.44, 0.9, PAL.hairline, 0.014);

  s.addText("-35%", {
    x: MX + halfL + 0.16,
    y: 5.4,
    w: halfL - 0.16,
    h: 0.54,
    fontFace: FONT_EN,
    fontSize: 28,
    bold: true,
    color: PAL.amberDeep,
    valign: "middle",
    margin: 0,
  });
  s.addText("26m → 17m", {
    x: MX + halfL + 0.16,
    y: 5.98,
    w: halfL - 0.16,
    h: 0.34,
    fontFace: FONT_EN,
    fontSize: 13.5,
    color: PAL.muted,
    valign: "middle",
    margin: 0,
  });

  // Right Hero (69%): Looping GIF (980x624, 7.0s exact), flush right
  addCleanMedia(s, "loop-nyx-evolve.gif", rightX, 1.44, rightW, 5.36, {
    isLoop: true,
    hAlign: "right",
    caption: "Nyx 上下文面板 · 项目摘要与经验便签本地演进（7.0s）",
    captionColor: PAL.text,
    pad: 0.04,
  });
}

// ============================================================================
// P9 · 实战落地 BlackNote v2 — Visual LEFT (66%) + Bare Proof Numbers RIGHT (31%)
// ============================================================================
{
  const s = newSlide(9);
  addHeader(s, 9, "08 · FLAGSHIP PROOF", "真刀真枪落地：持续多轮打磨同一款产品 BlackNote v2");

  // Rhythm Switch: Giant real live capture flush LEFT, quiet bare metrics on RIGHT!
  const leftW = 6.2;
  const gap = 0.65;
  const rightX = MX + leftW + gap;
  const rightW = CW - leftW - gap; // 5.123

  addCleanMedia(s, "blacknote-v2-live-v06.png", MX, 1.44, leftW, 5.36, {
    hAlign: "left",
    caption: "线上实拍（:3001）：极简黑白社区 · 7 真图封面 · 0 报错",
    captionBold: true,
    captionColor: PAL.text,
    captionAlign: "left",
    pad: 0.04,
  });

  // Right bare editorial proof column (ZERO cards!)
  s.addText("端到端实测战果", {
    x: rightX,
    y: 1.54,
    w: rightW,
    h: 0.34,
    fontFace: FONT_ZH,
    fontSize: 14.5,
    bold: true,
    color: PAL.amber,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("多图瀑布流 · 自定义收藏夹 · 跨轮回归", {
    x: rightX,
    y: 1.9,
    w: rightW,
    h: 0.34,
    fontFace: FONT_ZH,
    fontSize: 13.5,
    color: PAL.muted,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  const proofNums = [
    { val: "144 / 144", lbl: "自动化测试全绿", sub: "多图、楼中楼、收藏夹全覆盖", col: PAL.green },
    { val: "772 RPS", lbl: "500 篇真图高压压测", sub: "5 核心接口 P95 均 < 5 ms", col: PAL.amberDeep },
    { val: "13 / 13", lbl: "R2 跨轮首次一次过", sub: "双项目并发 484s · 0 锁冲突", col: PAL.green },
  ];

  proofNums.forEach((p, i) => {
    const py = 2.48 + i * 1.44;
    addHLine(s, rightX, py, rightW, PAL.hairline, 0.014);
    s.addText(p.val, {
      x: rightX,
      y: py + 0.16,
      w: rightW,
      h: 0.56,
      fontFace: FONT_EN,
      fontSize: 33,
      bold: true,
      color: p.col,
      valign: "middle",
      margin: 0,
    });
    s.addText(p.lbl, {
      x: rightX,
      y: py + 0.74,
      w: rightW,
      h: 0.32,
      fontFace: FONT_ZH,
      fontSize: 15.5,
      bold: true,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(p.sub, {
      x: rightX,
      y: py + 1.06,
      w: rightW,
      h: 0.28,
      fontFace: FONT_ZH,
      fontSize: 13.5,
      color: PAL.muted,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
  });
}

// ============================================================================
// P10 · 工程反思 — Pure Full-Canvas Typographic Contrast (Strikethrough → Big Insight)
// ============================================================================
{
  const s = newSlide(10);
  addHeader(s, 10, "09 · BONUS · ENGINEERING REFLECTIONS", "两条反直觉的工程反思：少做一点，反而更稳");

  // ZERO boxes, ZERO cards! Pure Warm Editorial Stone breathing space readable in 2s from 10m!
  const lessons = [
    {
      num: "01",
      oldText: "自己从头造一个内置 Coding Agent 循环",
      newBig: "0 行内置循环：专心管好外部强手",
      detail: "架构测试机械锁死不走回头路 · 持久 CLI + MCP 统一驱动 pi / opencode",
      col: PAL.amberDeep,
      y: 1.72,
    },
    {
      num: "02",
      oldText: "写死静态 YAML 流水线（Rail）防 AI 犯错",
      newBig: "净删 9,269 行：从 Rail 改为 Fence",
      detail: "Markdown Skill 软引导 + worktree / write_scope / DiffGate 硬护栏，越轻越稳",
      col: PAL.green,
      y: 4.38,
    },
  ];

  // Clean horizontal separator between the two reflections
  addHLine(s, MX, 4.08, CW, PAL.hairline, 0.016);

  lessons.forEach((l) => {
    // Big muted index on far left
    s.addText(l.num, {
      x: MX,
      y: l.y + 0.06,
      w: 0.96,
      h: 0.72,
      fontFace: FONT_EN,
      fontSize: 34,
      bold: true,
      color: PAL.hairline,
      valign: "middle",
      margin: 0,
    });

    const tx = MX + 1.16;
    const tw = CW - 1.16;

    // Strikethrough old intuition (light muted gray)
    s.addText(
      [
        { text: "旧直觉   ", options: { fontFace: FONT_ZH, fontSize: 15, color: PAL.faint } },
        { text: l.oldText, options: { fontFace: FONT_ZH, fontSize: 18, color: PAL.faint, strike: true } },
      ],
      {
        x: tx,
        y: l.y,
        w: tw,
        h: 0.44,
        valign: "middle",
        margin: 0,
        lang: "zh-CN",
      }
    );

    // Giant bold conclusion (unmistakable 10m focal point!)
    s.addText(`→  ${l.newBig}`, {
      x: tx,
      y: l.y + 0.56,
      w: tw,
      h: 0.72,
      fontFace: FONT_ZH,
      fontSize: 31,
      bold: true,
      color: l.col,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });

    // Single quiet supporting line
    s.addText(l.detail, {
      x: tx + 0.56,
      y: l.y + 1.38,
      w: tw - 0.56,
      h: 0.4,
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
// P11 · VisionQA 实战提效 — Positive Throughput Hero (3 天 119 PR) + Asymmetric Dual Visuals
// ============================================================================
{
  const s = newSlide(11);
  addHeader(s, 11, "10 · BONUS · VISIONQA IN PRACTICE", "只看屏幕点鼠标：VisionQA 撑起高频黑盒 UI 验收");

  // Top open editorial hero strip: Giant real throughput number on left + concise positive takeaway on right
  const metricW = 4.38;
  s.addText(
    [
      { text: "3 天", options: { fontFace: FONT_ZH, fontSize: 34, bold: true, color: PAL.amberDeep } },
      { text: "  合入  ", options: { fontFace: FONT_ZH, fontSize: 18, bold: true, color: PAL.muted } },
      { text: "119", options: { fontFace: FONT_EN, fontSize: 40, bold: true, color: PAL.amberDeep } },
      { text: " 个 PR", options: { fontFace: FONT_ZH, fontSize: 18, bold: true, color: PAL.amberDeep } },
    ],
    {
      x: MX,
      y: 1.4,
      w: metricW,
      h: 0.88,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );

  addVLine(s, MX + metricW + 0.16, 1.5, 0.72, PAL.hairline, 0.016);

  const rx = MX + metricW + 0.44;
  const rw = CW - metricW - 0.44;
  s.addText("裁剪 Computer-Use 为「纯视觉点击 + 标尺取证」，反而更稳", {
    x: rx,
    y: 1.44,
    w: rw,
    h: 0.38,
    fontFace: FONT_ZH,
    fontSize: 16.5,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("零 DOM 耦合 · 8 支完整实录自动录屏 · 省去大量人工手点 UI 注意力", {
    x: rx,
    y: 1.86,
    w: rw,
    h: 0.36,
    fontFace: FONT_ZH,
    fontSize: 14.5,
    color: PAL.green,
    bold: true,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Asymmetric Dual Evidence Showcase: Primary Action Click (60%) vs Secondary Ruler Input (37%)
  const imgGap = 0.34;
  const heroW = 7.12;
  const subW = CW - heroW - imgGap; // 4.513

  addCleanMedia(s, "visionqa-crosshair.png", MX, 2.44, heroW, 4.38, {
    hAlign: "left",
    caption: "主证据：红点准星纯鼠标点击 click(106, 121) + 自动录屏取证",
    captionBold: true,
    captionColor: PAL.text,
    captionAlign: "left",
    pad: 0.04,
  });

  addCleanMedia(s, "visionqa-ruler.png", MX + heroW + imgGap, 3.02, subW, 3.44, {
    hAlign: "right",
    caption: "视觉输入：100px 坐标标尺截屏",
    captionColor: PAL.muted,
    captionSize: 12.5,
    pad: 0.04,
  });
}

// ============================================================================
// P12 · 总结与 Q&A — 4 Bare Hairline Columns + Quiet Open-Canvas Closing
// ============================================================================
{
  const s = newSlide(12);
  addHeader(s, 12, "11 · SUMMARY & Q&A", "总结：少打扰人，靠隔离与独立验货交付软件");

  // Top: 4 bare open columns separated ONLY by 1px vertical hairlines (ZERO card grid!)
  const pillars = [
    { num: "01", title: "四席对齐需求", sub: "Council 挑刺收口", col: PAL.amber },
    { num: "02", title: "单框隔离并行", sub: "Hermes 分车道 + 围栏", col: PAL.amber },
    { num: "03", title: "独立防作弊验货", sub: "冷启动 Argus + Test-Diff", col: PAL.green },
    { num: "04", title: "极简界面 + Nyx", sub: "L0 聚焦 + 本地 MD", col: PAL.green },
  ];
  const pw = CW / 4;
  pillars.forEach((p, i) => {
    const px = MX + i * pw;
    if (i > 0) {
      addVLine(s, px, 1.72, 1.38, PAL.hairline, 0.014);
    }
    const padL = i === 0 ? 0.02 : 0.28;
    s.addText(p.num, {
      x: px + padL,
      y: 1.66,
      w: pw - padL - 0.14,
      h: 0.34,
      fontFace: FONT_EN,
      fontSize: 15,
      bold: true,
      color: p.col,
      valign: "middle",
      margin: 0,
    });
    s.addText(p.title, {
      x: px + padL,
      y: 2.06,
      w: pw - padL - 0.14,
      h: 0.44,
      fontFace: FONT_ZH,
      fontSize: 19,
      bold: true,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(p.sub, {
      x: px + padL,
      y: 2.58,
      w: pw - padL - 0.14,
      h: 0.36,
      fontFace: FONT_ZH,
      fontSize: 14.5,
      color: PAL.muted,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
  });

  // Single quiet horizontal hairline + 1-line team tracks
  addHLine(s, MX, 3.44, CW, PAL.hairline, 0.014);
  s.addText(
    [
      { text: "三条并行开发线   ", options: { fontFace: FONT_ZH, fontSize: 14.5, bold: true, color: PAL.amber } },
      { text: "主线 A · 底座与调度     |     主线 B · 独立验货与评测     |     主线 C · 对齐剧场与工作台", options: { fontFace: FONT_ZH, fontSize: 14.5, color: PAL.muted } },
    ],
    {
      x: MX,
      y: 3.64,
      w: CW,
      h: 0.44,
      align: "center",
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );
  addHLine(s, MX, 4.26, CW, PAL.hairline, 0.014);

  // Calm open-canvas closing focal point (ZERO heavy box!)
  const mark = getAssetMeta("olympus-mark.png");
  const qMark = 0.68;
  const qTextW = 5.1;
  const qGroupW = qMark + 0.24 + qTextW;
  const qStartX = (SLIDE_W - qGroupW) / 2;
  s.addImage({
    data: mark.dataUri,
    altText: "OlympusMark",
    x: qStartX,
    y: 4.92,
    w: qMark,
    h: qMark,
  });
  s.addText("Thank You & Q&A", {
    x: qStartX + qMark + 0.24,
    y: 4.9,
    w: qTextW,
    h: 0.72,
    fontFace: FONT_EN,
    fontSize: 34,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
  });
  s.addText("欢迎各位老师批评指正、随时提问  ·  全套代码、工程笔记与验收实录均已归档仓库", {
    x: MX,
    y: 5.84,
    w: CW,
    h: 0.4,
    fontFace: FONT_ZH,
    fontSize: 15,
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

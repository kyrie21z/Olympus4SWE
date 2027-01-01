#!/usr/bin/env node
/**
 * Olympus4SWE 2026-12-31 Pre-Defense Presentation Deck Builder (14 slides)
 *
 * Visual Communication Standard (10m Presentation Deck):
 *   - Palette: Warm Editorial Stone (60% open canvas #FBF9F4 | 30% ink & hairlines #2B2926/#6A655D/#DDD4C5 | 10% single accent #A8621B)
 *   - Semantic Accents: #1F6E58 (Argus Green, verified/pass only) | #B83B2A (Single-point isolation & T4b interception on P8/P10)
 *   - Anti-Card-Disease: Whitespace grouping (inter-group >= 2x intra-group) + 1px hairlines instead of equal rounded card grids
 *   - Single Focal Point per slide (3-second Squint Test) & varied composition rhythm across consecutive slides
 *   - Fonts: Microsoft YaHei (CJK) + Segoe UI (Latin / Numbers), 100% Windows native, bound via eafont.py
 *   - Animated Demos: 4 two-pass palette GIF loops embedded natively on P5 / P6 / P10 / P11 (exact ANMF timing, loop=0)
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
const FONT_SERIF = "Georgia";

const SLIDE_W = 13.333;
const SLIDE_H = 7.5;
const MX = 0.68;
const CW = SLIDE_W - MX * 2; // 11.973
const TOTAL_SLIDES = 14;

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
  1: `大家好，这是我们的项目 Olympus4SWE。
大模型写代码已经很强了，但真用它同时推多个工程时，人反而被刷屏日志和反复核查绑死了。所以我们的核心目标就两个：Relieve Attention——缓解工程师的注意力消耗，以及 Build Trust——用确定性工程机制让人真正敢放手。`,

  2: `不管是做游戏还是做软件工程，我们都有一个很明确的感受：AI 能写很好的代码，但它没有「体验」的能力——写得出伤害公式，但不知道什么叫打击感「爽」；写得出前端组件，但不知道什么交互才「顺手」。
所以人的注意力本该留给定需求、磨体验、把方向。但现实里根本撒不开手，因为卡着三个换更强模型也解不开的系统难题：
第一，多任务并行下，信息给太多会刷屏、给太少像黑盒；
第二，需求一模糊，单模型就顺着你脑补，埋头写歪方向；
第三，写代码的人自己验货，既容易考卷漂移，又容易偷改测试、盲区放水。`,

  3: `[指架构图] 这是我们整个系统的层级架构，从上到下分成三层。
最上层是 Zeus，我们希望用户大多数时间只跟它交互——你只需要守着这一个对话框，从派发任务、中间拍板，到最后验收成果。
往下一层，每个项目对应一个独立的 Hermes，各自独立、互不干扰。Hermes 就是一个 orchestrator，负责任务的动态编排：需求比较模糊的，先拉起 Council 把规格对齐，再派多个 Hephaestus 在隔离环境里并行写代码；简单清晰的改动，就直接跳过 Council，选合适的工作流开干。
代码写完之后，不会让写代码的人自己验货，而是必须跨过隔离边界，交给 Argus 在只读沙盒里独立验货，两轮不过就自动停下来交给人拍板。底层的 Nyx 负责把历史偏好和踩过的坑沉淀下来，按层级回流给上层。
[指右侧漏斗] 之所以做成这种层级结构，是因为每一层都在帮上一层消化细节：底层跑完所有的代码改动、日志和验货截图，Hermes 消化掉项目内的调度和返工，真正冒泡到 Zeus 和人眼前的，只有最终成果和极少数必须由人做决定的时候。这就是我们在架构层面消解注意力的方式。`,

  4: `接下来看怎么解决“需求模糊、模型顺着人脑补”的问题。我们做了 Olympus Council，核心规则只有一条：对齐阶段只聊产品规则和用户体验，禁止提前讨论技术实现。
我们在代码里直接限制了这部分讨论，不让它聊 API、数据库或者代码怎么写，逼着它把产品边界想清楚。
整个流程分四步：第一步，Captain 先拆出 2 到 4 个最关键的模糊点；
第二步，三个角色独立并行分析，职责完全不重叠——Researcher 只查现有代码和系统事实，Logician 只抠业务规则和边界条件，Critic 专门质疑值不值得做、提出更轻的方案；
第三步，三个人互相看对方的报告，直接做交叉质证；
第四步，Captain 把客观规则自动收口，只把真正需要人定调的 1 到 3 个产品选择题推到面前。`,

  5: `[指右侧动图] 直接看一个 BlackNote 通知中心的真实案例。右边是实际运行画面，讨论都在侧栏完成，主对话框保持干净。
[指左侧案例] 举三个大家平时用 App 都会碰到的细节，看他们是怎么互相制约的：
第一，Logician 发现一个漏洞：别人给你点赞后又取消了，通知可能还显示未读，他原本想记一套复杂状态去还原；Critic 直接反对，说太绕了，取消赞就减 1，减到 0 直接把这条通知删掉最干净。
第二，Critic 提议砍掉“单条标为已读”按钮，觉得点进文章自然就已读了；但 Logician 和 Researcher 一起反驳他——很多时候用户只想把某条通知标成已读，不想被迫点进正文。
第三，关于删掉主评论后，下面回复的通知怎么处理，Researcher 直接去翻了源码，确认删主评论本来就会连带删掉回复，所以对应通知也必须一起撤回。
最后 9 轮辩论自动收敛了 4 条共识，推到人面前的只剩 3 道需要定调的产品选择题，几秒就能拍板。`,

  6: `需求对齐之后，任务落地靠的是 Hermes 的动态编排。
[指上方动图] 上面是我们 L2 详情页的实际运行画面，可以看到动态拆出的执行波次和 Argus 验货回路。
在底层，Hermes 会按任务类型动态选路：既可以直接走覆盖全场景的 9 条成熟工作流——需求模糊走对齐和蓝图，日常开发按大小分流全功能开发、定点修补或快修，开放比选和性能调优走双方案赛马或基准爬坡，排障走只读调查或完整 TDD；也可以在自由拆波次时，按需给单个 Worker 挂载对应的 Markdown Skill 组合执行。`,

  7: `底层细节压下去了，前端怎么呈现也很关键：信息铺太满会打扰人，但什么都看不到又会让人发慌。
[指左图] 所以我们做了渐进式披露。左边是 L0 主界面，平时只留一个安静的 Zeus 对话框，后台多项目并行不刷屏，只在需要拍板或交付总结时出现；左上角浮层只给极简运行进度，右上角是同项目历史会话召回。
[指右图] 一旦你想深挖或审计，随时可以点开右边的白盒详情，或者下钻进 L2——执行轨迹、工具调用、Token 账本和事件流全都透明可查。平时不打扰，想查随时能看到底。`,

  8: `验证体系让人敢放手，靠的是三道防线。
[指顶轨] 第一道，开工前冻结 AcceptanceSpec 验货单并锁哈希，杜绝事后倒推标准。
[指中线与右区] 第二道，写代码的 Hephaestus 严禁自评，先过测试防作弊检查，再切空白会话和只读沙盒，由 Argus 按单起真服务、开浏览器并结合 VisionQA 独立实跑，把截图和日志落盘。
[指最右] 第三道，连 Argus 也不盲信，由确定性代码逐条核对磁盘实证：缺截图或日志直接降级未验证；默认两轮不过自动止损交人拍板。
但 DOM 断言测不出错位和遮挡，所以我们把纯视觉黑盒验收 VisionQA 接进了 Argus。`,

  9: `[指左图] 单测和 DOM 全绿不代表界面好用，可全靠人肉点页面又太耗注意力。VisionQA 替人扫清页面点测，把注意力留给高阶审美。
[指右上方两条] 它在隔离浏览器里不读 DOM，只看像素标尺像真人一样点鼠标并录屏，专抓错位、遮挡和点不动；后台同步抓控制台报错和接口 5xx，缺截图实证自动降级未通过。
[指右下方] 现已接入 Argus 实跑 84 张图零异常，并自动带图回传 Zeus 交付卡。`,

  10: `[指右侧动图] 刚才 84 张图是视觉交互巡检，这页看整套业务的全量验收证据包——右边就是 Argus 产出的逐条清单和 27 张真机截图，点开即可核查。
[指左侧三条] 开工前锁死的 11 条验收全部通过、0 红牌，2 条优化黄牌建议也如实摆在台面上，不藏问题。测试防作弊拦截和达上限自动止损也都经过正反对照实测，超限强制转交 Zeus 裁决，绝不死循环烧钱。`,

  11: `- 定位：不炫黑盒向量库，用「双轨事实源 + 分层权限」守住每层上下文
- 双轨：Markdown 提炼层（可读可改）+ SQLite 原始底账 + 本地可重建 FTS5
- 权限矩阵：L0 Zeus 唯一写全局；L1/L1.5 隔断他项与底层 HOW；L2 按需直注 ≤2 坑；Argus 清零盲审、红转绿单向沉淀
- 混合召回：v1.0.0 已落地 Nyx × KyMem 三通道混合召回与 Pre-Turn 确定性注入（24-query 评测 R@1 85.7% → 100.0%，Argus 盲审严格 0% 注入）
- 实测收口：BlackNote 跨轮召回后 13/13 一次过，耗时 -35%（右侧实机循环演示）`,

  12: `- 主题：最难的克制——为了更稳，我们亲手删掉了什么
- 左「0 行」：第一性原理定边界（Attention Relief × Build Trust），不造 Coding Agent 轮子，架构单测锁死接入 pi / opencode
- 右「-9,269 行」：踩出来的独立判断力；AI 单看都对、叠起来成僵硬铁轨，拆 Rail 留 Fence，把自由度还给强模型
- 一句收束：少做一点，系统反而更稳`,

  13: `- 方法：Living Dogfooding——每加一项新能力，直接拿零依赖 BlackNote 真刀真枪迭代一个真实特性
- 左图：线上实拍 65 篇满屏瀑布流（极简黑白技术图、三流推荐、Thread 长线程、投票 Poll、私信与命令面板）
- 右侧 3 个最新指标：65 篇全功能社区落地（含 F16 禅模式与 F14 版本历史 Diff）；288/288 自动化测试全绿、公开仓走标准 Issue → PR → CI 流程（含并发 PR + GitHub Actions CI 自动解冲突返修）；772 RPS、P95 < 5 ms、多轮 Argus VisionQA 零报错
- 价值：同步暴露隐藏缺陷，滚雪球沉淀真实交付`,

  14: `- 回扣主线：Relieve Attention × Build Trust——释放稀缺注意力，让人回到定需求、磨体验、做拍板
- 双支柱：架构与前端降噪 × 工程级 Build Trust
- 闭环状态：Council 对齐 → Hermes 自由编排 → Argus 零信任 + VisionQA 验货 → Nyx 分层上下文，全链路已落地
- Q&A：全套代码、工程笔记与验收实录已归档，请老师批评指正`,
};

// ---------- Presentation Setup ----------
const pres = new pptxgen();
pres.layout = "LAYOUT_WIDE"; // 13.333 x 7.5 in
pres.author = "Olympus4SWE Team";
pres.company = "Olympus4SWE";
pres.title = "Olympus4SWE 课程预答辩";
pres.subject = "Relieve Attention  ×  Build Trust：层级架构降噪 × 确定性工程背书";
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
  s.addText("Olympus4SWE · v1.0.0 课程预答辩", {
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
// P1 · 封面 — Zeus × Hermes Bronze Astrolabe Halo Edition (Native Editable)
// ============================================================================
{
  const s = newSlide(1);
  const coverBg = getAssetMeta("cover-zeus-hermes.png");
  const mark = getAssetMeta("olympus-mark.png");

  // Full-bleed 16:9 copperplate artwork seamlessly matched to #FBF9F4 master canvas
  s.addImage({
    data: coverBg.dataUri,
    altText: "Zeus and Hermes Bronze Astrolabe Cover Artwork",
    x: 0,
    y: 0,
    w: SLIDE_W,
    h: SLIDE_H,
  });

  // Top & bottom ultra-fine warm bronze master hairlines
  const COVER_LINE = "DDCAB0";
  const COVER_GOLD = "9C6521";
  const COVER_GOLD_RULE = "CFA56F";
  const COVER_INK = "241F1A";
  const COVER_SUB_INK = "363029";
  const COVER_MUTED = "665E54";
  const COVER_FOOTER = "776E62";
  const COVER_CAPTION = "9A9083";

  addHLine(s, 0.48, 0.25, SLIDE_W - 0.96, COVER_LINE, 0.012);
  addHLine(s, 0.48, 7.24, SLIDE_W - 0.96, COVER_LINE, 0.012);

  // Whisper-quiet engraving captions strictly beneath Zeus (cx=1.868) & Hermes (cx=11.458)
  s.addText("ZEUS", {
    x: 1.868 - 0.9,
    y: 5.84,
    w: 1.8,
    h: 0.24,
    fontFace: FONT_SERIF,
    fontSize: 10,
    charSpacing: 4.5,
    color: COVER_CAPTION,
    align: "center",
    valign: "middle",
    margin: 0,
  });
  s.addText("HERMES", {
    x: 11.458 - 0.9,
    y: 5.84,
    w: 1.8,
    h: 0.24,
    fontFace: FONT_SERIF,
    fontSize: 10,
    charSpacing: 4.5,
    color: COVER_CAPTION,
    align: "center",
    valign: "middle",
    margin: 0,
  });

  // Center pure-ivory safe stage (strictly inside x=[3.48 .. 9.85] in, zero halo overlap)
  const CX = SLIDE_W / 2;

  // Eyebrow with subtle bronze flanking dashes
  const eyeW = 1.80;
  const eyeDashW = 0.26;
  const eyeDashGap = 0.14;
  addHLine(s, CX - eyeW / 2 - eyeDashGap - eyeDashW, 2.085, eyeDashW, COVER_GOLD_RULE, 0.012);
  addHLine(s, CX + eyeW / 2 + eyeDashGap, 2.085, eyeDashW, COVER_GOLD_RULE, 0.012);
  s.addText("课程预答辩 · v1.0.0", {
    x: CX - 1.3,
    y: 1.93,
    w: 2.6,
    h: 0.31,
    fontFace: FONT_ZH,
    fontSize: 11.5,
    charSpacing: 2.0,
    color: "8A541C",
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Brand emblem centered directly above title
  const markSize = 0.50;
  s.addImage({
    data: mark.dataUri,
    altText: "OlympusMark",
    x: CX - markSize / 2,
    y: 2.40,
    w: markSize,
    h: markSize,
  });

  // Classical Roman serif wordmark (Windows 100% native Georgia Bold)
  s.addText("Olympus4SWE", {
    x: CX - 2.9,
    y: 2.99,
    w: 5.8,
    h: 0.86,
    fontFace: FONT_SERIF,
    fontSize: 47,
    bold: true,
    charSpacing: 0.8,
    color: COVER_INK,
    align: "center",
    valign: "middle",
    margin: 0,
  });

  // Core positioning (boss-approved tagline, clean breathing room below title)
  s.addText("一款让你敢撒手的工程系统", {
    x: CX - 2.5,
    y: 4.02,
    w: 5.0,
    h: 0.40,
    fontFace: FONT_ZH,
    fontSize: 19.5,
    bold: false,
    charSpacing: 2.2,
    color: "2F2A24",
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Main slogan in Georgia Bold amber-gold with short fine gold rules on both sides
  const sloganRuleHalf = 2.34;
  const sloganRuleW = 0.36;
  addHLine(s, CX - sloganRuleHalf - sloganRuleW, 4.825, sloganRuleW, COVER_GOLD_RULE, 0.014);
  addHLine(s, CX + sloganRuleHalf, 4.825, sloganRuleW, COVER_GOLD_RULE, 0.014);
  s.addText(
    [
      {
        text: "Relieve Attention",
        options: {
          fontFace: FONT_SERIF,
          fontSize: 19,
          bold: true,
          charSpacing: 0.6,
          color: COVER_GOLD,
        },
      },
      {
        text: "  ×  ",
        options: {
          fontFace: FONT_SERIF,
          fontSize: 18,
          bold: false,
          charSpacing: 0,
          color: "BA8B4F",
        },
      },
      {
        text: "Build Trust",
        options: {
          fontFace: FONT_SERIF,
          fontSize: 19,
          bold: true,
          charSpacing: 0.6,
          color: COVER_GOLD,
        },
      },
    ],
    {
      x: CX - 2.45,
      y: 4.62,
      w: 4.9,
      h: 0.40,
      align: "center",
      valign: "middle",
      margin: 0,
    }
  );

  // Subtitle
  s.addText("层级架构降噪 × 独立实证验货 · 释放工程师的稀缺注意力", {
    x: CX - 2.75,
    y: 5.10,
    w: 5.5,
    h: 0.32,
    fontFace: FONT_ZH,
    fontSize: 12,
    charSpacing: 0.5,
    color: COVER_MUTED,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Minimal bottom team & date row
  s.addText(
    [
      {
        text: "汇报团队：张琰翔 · 何承泽 · 章家齐 · 罗愉博 · 张翔 · 胡钰杰",
        options: {
          fontFace: FONT_ZH,
          fontSize: 11,
          charSpacing: 0.4,
          color: COVER_FOOTER,
        },
      },
      {
        text: "   |   ",
        options: {
          fontFace: FONT_ZH,
          fontSize: 11,
          charSpacing: 0,
          color: "C7A77E",
        },
      },
      {
        text: "2026-12-31",
        options: {
          fontFace: FONT_EN,
          fontSize: 11,
          charSpacing: 0.6,
          color: "8A7F72",
        },
      },
    ],
    {
      x: CX - 3.6,
      y: 6.84,
      w: 7.2,
      h: 0.30,
      align: "center",
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );
}

// ============================================================================
// P2 · 问题定义 — First-Principles Division + 3 Decoupled Structural Challenges
// ============================================================================
{
  const s = newSlide(2);
  addHeader(s, 2, "01 · PROBLEM STATEMENT", "模型已经够强，人为什么还是不敢撒手？");

  // Left 37%: Calm high-contrast cognitive anchor (zero nested boxes)
  const leftW = 4.48;
  const rightX = MX + leftW + 0.52;
  const rightW = CW - leftW - 0.52; // 6.973

  s.addShape(SH.RECTANGLE, {
    x: MX,
    y: 1.56,
    w: leftW,
    h: 5.06,
    fill: { color: PAL.surface },
    line: { type: "none" },
  });
  addVLine(s, MX, 1.56, 5.06, PAL.amber, 0.06);

  s.addText("第一性分工", {
    x: MX + 0.36,
    y: 1.80,
    w: leftW - 0.64,
    h: 0.32,
    fontFace: FONT_ZH,
    fontSize: 13.5,
    bold: true,
    color: PAL.amber,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("AI 很会写代码，\n但没有「体验」的能力", {
    x: MX + 0.36,
    y: 2.18,
    w: leftW - 0.64,
    h: 1.02,
    fontFace: FONT_ZH,
    fontSize: 22.5,
    bold: true,
    color: PAL.text,
    lineSpacingMultiple: 1.28,
    valign: "top",
    margin: 0,
    lang: "zh-CN",
  });

  addHLine(s, MX + 0.36, 3.36, leftW - 0.72, PAL.hairline, 0.014);

  // Two clean division rows
  s.addText("人该做的", {
    x: MX + 0.36,
    y: 3.54,
    w: leftW - 0.64,
    h: 0.28,
    fontFace: FONT_ZH,
    fontSize: 13,
    bold: true,
    color: PAL.amber,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("定需求 · 磨体验 · 做拍板", {
    x: MX + 0.36,
    y: 3.82,
    w: leftW - 0.64,
    h: 0.38,
    fontFace: FONT_ZH,
    fontSize: 17.5,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  s.addText("AI 已胜任", {
    x: MX + 0.36,
    y: 4.30,
    w: leftW - 0.64,
    h: 0.28,
    fontFace: FONT_ZH,
    fontSize: 13,
    bold: true,
    color: PAL.muted,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("写代码 · 并行跑 · 验回归", {
    x: MX + 0.36,
    y: 4.58,
    w: leftW - 0.64,
    h: 0.38,
    fontFace: FONT_ZH,
    fontSize: 17.5,
    bold: true,
    color: PAL.muted,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Amber fracture line + inverted reality punchline
  addHLine(s, MX + 0.36, 5.14, leftW - 0.72, PAL.amber, 0.024);

  s.addText("现实却倒挂：3 个结构性死结，\n单靠更强模型解不开", {
    x: MX + 0.36,
    y: 5.36,
    w: leftW - 0.64,
    h: 1.02,
    fontFace: FONT_ZH,
    fontSize: 16.5,
    bold: true,
    color: PAL.amberDeep,
    lineSpacingMultiple: 1.34,
    valign: "top",
    margin: 0,
    lang: "zh-CN",
  });

  // Right 58%: Open canvas F-pattern hairline list (3 decoupled structural challenges, ZERO cards)
  const rows = [
    {
      num: "01",
      title: "并行与信息可见性悖论",
      sub: "全铺日志刷屏淹死注意力，全藏沦为黑盒焦虑\n（单靠多开终端解不开）",
    },
    {
      num: "02",
      title: "需求模糊 × 模型顺从偏见",
      sub: "单模型爱顺着脑补、过早收敛，\n埋头写完 20 个文件才发现方向歪了",
    },
    {
      num: "03",
      title: "考卷漂移 × 编码者自证失灵",
      sub: "写完再画靶 + 同源上下文 Reward Hacking\n（偷改测试、盲区放水）",
    },
  ];

  const rowH = 1.68;
  const startY = 1.56;
  rows.forEach((r, i) => {
    const ry = startY + i * rowH;
    if (i > 0) {
      addHLine(s, rightX, ry, rightW, PAL.hairline, 0.014);
    }
    s.addText(r.num, {
      x: rightX,
      y: ry + 0.28,
      w: 0.74,
      h: 0.48,
      fontFace: FONT_EN,
      fontSize: 25,
      bold: true,
      color: PAL.amber,
      valign: "middle",
      margin: 0,
    });
    s.addText(r.title, {
      x: rightX + 0.86,
      y: ry + 0.26,
      w: rightW - 0.86,
      h: 0.48,
      fontFace: FONT_ZH,
      fontSize: 21,
      bold: true,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(r.sub, {
      x: rightX + 0.86,
      y: ry + 0.80,
      w: rightW - 0.86,
      h: 0.74,
      fontFace: FONT_ZH,
      fontSize: 15,
      color: PAL.muted,
      lineSpacingMultiple: 1.36,
      valign: "top",
      margin: 0,
      lang: "zh-CN",
    });
  });
}

// ============================================================================
// P3 · 全局架构树 — Native Vector Top-Down Hierarchy + Right Attenuation Funnel
// ============================================================================
{
  const s = newSlide(3);
  addHeader(s, 3, "02 · ARCHITECTURE TREE", "全局架构树：Zeus 居顶统领，信息自底向上逐层衰减");

  // Helper for orthogonal vector connectors
  const addLineSeg = (x1, y1, x2, y2, opts = {}) => {
    const x = Math.min(x1, x2);
    const y = Math.min(y1, y2);
    const w = Math.abs(x2 - x1);
    const h = Math.abs(y2 - y1);
    const line = {
      color: opts.color || PAL.amber,
      pt: opts.pt ?? 1.4,
    };
    if (opts.dash) line.dashType = opts.dash;
    if (opts.beginArrow) line.beginArrowType = opts.beginArrow;
    if (opts.endArrow) line.endArrowType = opts.endArrow;
    s.addShape(SH.LINE, {
      x,
      y,
      w,
      h,
      flipH: x2 < x1,
      flipV: y2 < y1,
      line,
    });
  };

  // Layout geometry:
  //   Left Main Tree (~77% CW): x = 0.68 .. 9.90 (w = 9.22)
  //     - Far-left level labels: x = 0.68 .. 1.82 (w = 1.14)
  //     - Dedicated Nyx green dashed return channel: x = 1.96 (100% clear of all text)
  //     - Tree nodes canvas: x = 2.10 .. 9.90 (w = 7.80)
  //   Vertical divider: x = 10.00
  //   Right Attenuation Axis (~21% CW): x = 10.12 .. 12.65 (w = 2.53)
  const labelX = MX;
  const labelW = 1.14;
  const nyxLaneX = 1.96;
  const treeX = 2.1;
  const treeEnd = 9.9;
  const treeW = treeEnd - treeX; // 7.80

  // Subtle horizontal dashed level guides across left tree region (aligned with bus lines)
  const bus1Y = 2.91;
  const bus2Y = 4.16;
  [bus1Y, bus2Y, 6.06].forEach((gy) => {
    addLineSeg(labelX, gy, labelX + labelW, gy, { color: PAL.hairline, pt: 0.75, dash: "dash" });
    addLineSeg(treeX, gy, treeEnd, gy, { color: PAL.hairline, pt: 0.75, dash: "dash" });
  });

  // Far-left minimal level labels
  const levelLabels = [
    { y: 1.94, h: 0.72, title: "L0 · 主控顶层", sub: "唯一塔尖入口", col: PAL.amberDeep },
    { y: 3.16, h: 0.68, title: "L1 · 项目分枝", sub: "Hermes 信使路由", col: PAL.text },
    { y: 4.58, h: 0.76, title: "L2 · 受控执行", sub: "编码与验货分离", col: PAL.text },
    { y: 6.22, h: 0.52, title: "跨轮演进底座", sub: "", col: PAL.green },
  ];
  levelLabels.forEach((lv) => {
    s.addText(lv.title, {
      x: labelX,
      y: lv.y,
      w: labelW,
      h: lv.sub ? 0.34 : lv.h,
      fontFace: FONT_ZH,
      fontSize: 10.2,
      bold: true,
      color: lv.col,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    if (lv.sub) {
      s.addText(lv.sub, {
        x: labelX,
        y: lv.y + 0.34,
        w: labelW,
        h: 0.3,
        fontFace: FONT_ZH,
        fontSize: 8.8,
        color: PAL.muted,
        valign: "middle",
        margin: 0,
        lang: "zh-CN",
      });
    }
  });

  // ---- L0: Engineer Capsule -> Sole Centered Zeus Master Apex (NO sibling nodes!) ----
  const l0Y = 1.92;
  const l0H = 0.78;
  const zeusW = 3.84;
  const zeusCx = treeX + treeW / 2; // 6.00
  const zeusX = zeusCx - zeusW / 2; // 4.08

  // Engineer top capsule centered over Zeus
  const engW = 1.72;
  const engX = zeusCx - engW / 2;
  s.addShape(SH.ROUNDED_RECTANGLE, {
    x: engX,
    y: 1.36,
    w: engW,
    h: 0.32,
    rectRadius: 0.16,
    fill: { color: PAL.surface },
    line: { color: PAL.amber, pt: 0.9 },
  });
  s.addText("工程师（拍板）", {
    x: engX,
    y: 1.36,
    w: engW,
    h: 0.32,
    fontFace: FONT_ZH,
    fontSize: 10,
    bold: true,
    color: PAL.text,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  // Arrow: Engineer -> Zeus
  addLineSeg(zeusCx, 1.69, zeusCx, l0Y - 0.02, {
    color: PAL.amber,
    pt: 1.5,
    endArrow: "triangle",
  });

  // Zeus Master Node (sole focal apex at L0)
  s.addShape(SH.ROUNDED_RECTANGLE, {
    x: zeusX,
    y: l0Y,
    w: zeusW,
    h: l0H,
    rectRadius: 0.07,
    fill: { color: "FFF9EF" },
    line: { color: PAL.amber, pt: 1.9 },
  });
  s.addText("Zeus · 众神之主 · 全局主控入口", {
    x: zeusX + 0.08,
    y: l0Y + 0.08,
    w: zeusW - 0.16,
    h: 0.34,
    fontFace: FONT_ZH,
    fontSize: 12.6,
    bold: true,
    color: PAL.text,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("唯一入口 · 单对话统管 N 项目与跨项目裁决", {
    x: zeusX + 0.08,
    y: l0Y + 0.43,
    w: zeusW - 0.16,
    h: 0.26,
    fontFace: FONT_ZH,
    fontSize: 9.3,
    bold: true,
    color: PAL.amberDeep,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // ---- L1: Orthogonal Tree Branches from Zeus -> Hermes A / Hermes B / Project N ----
  // Project A gets extra width to show optional Council -> Hephaestus | Red Wall | Argus
  // Project B shows direct Hephaestus | Red Wall | Argus (clear change skips Council)
  const projA = { x: treeX, w: 3.92, cx: treeX + 1.96 }; // 2.10 .. 6.02, cx = 4.06
  const projB = { x: 6.18, w: 2.86, cx: 6.18 + 1.43 }; // 6.18 .. 9.04, cx = 7.61
  const projN = { x: 9.14, w: 0.76, cx: 9.14 + 0.38 }; // 9.14 .. 9.90, cx = 9.52

  const l1Y = 3.12;
  const l1H = 0.74;
  const l1MidY = l1Y + l1H / 2;

  // Trunk from Zeus -> horizontal bus -> 3 drops
  addLineSeg(zeusCx, l0Y + l0H, zeusCx, bus1Y, { color: PAL.amber, pt: 1.5 });
  addLineSeg(projA.cx, bus1Y, projB.cx, bus1Y, { color: PAL.amber, pt: 1.5 });
  addLineSeg(projB.cx, bus1Y, projN.cx, bus1Y, { color: PAL.faint, pt: 1.25, dash: "dash" });
  addLineSeg(projA.cx, bus1Y, projA.cx, l1Y - 0.02, {
    color: PAL.amber,
    pt: 1.5,
    endArrow: "triangle",
  });
  addLineSeg(projB.cx, bus1Y, projB.cx, l1Y - 0.02, {
    color: PAL.amber,
    pt: 1.5,
    endArrow: "triangle",
  });
  addLineSeg(projN.cx, bus1Y, projN.cx, l1Y - 0.02, {
    color: PAL.faint,
    pt: 1.25,
    dash: "dash",
    endArrow: "triangle",
  });

  // Shared L2 geometry
  const l2Y = 4.42;
  const l2H = 1.02;
  const l2MidY = l2Y + l2H / 2;
  const stackDx = 0.05;
  const stackDy = 0.05;

  // Helper to render stacked Hephaestus (×N) / Argus cards so A & B stay visually consistent
  const renderHephAndArgus = (hephX, hephW, argusX, argusW, hephLine3, hephLine3Size = 7.8) => {
    const stackRight = hephX + hephW + stackDx * 2;
    const wallX = (stackRight + argusX) / 2;

    // Hephaestus back shadow cards (2 stacked layers offset bottom-right)
    s.addShape(SH.ROUNDED_RECTANGLE, {
      x: hephX + stackDx * 2,
      y: l2Y + stackDy * 2,
      w: hephW,
      h: l2H,
      rectRadius: 0.06,
      fill: { color: "F4EFE6" },
      line: { color: "D5CBB9", pt: 0.9 },
    });
    s.addShape(SH.ROUNDED_RECTANGLE, {
      x: hephX + stackDx,
      y: l2Y + stackDy,
      w: hephW,
      h: l2H,
      rectRadius: 0.06,
      fill: { color: "FAF7F1" },
      line: { color: "B8AA95", pt: 1.0 },
    });

    // Hephaestus main card (Concurrent coding inside worktree fences)
    s.addShape(SH.ROUNDED_RECTANGLE, {
      x: hephX,
      y: l2Y,
      w: hephW,
      h: l2H,
      rectRadius: 0.06,
      fill: { color: "FFFFFF" },
      line: { color: PAL.muted, pt: 1.15 },
    });
    s.addText("Hephaestus (×N)", {
      x: hephX + 0.02,
      y: l2Y + 0.1,
      w: hephW - 0.04,
      h: 0.28,
      fontFace: FONT_EN,
      fontSize: 8.8,
      bold: true,
      color: PAL.text,
      align: "center",
      valign: "middle",
      margin: 0,
    });
    s.addText("工匠神 · 沙盒编码", {
      x: hephX + 0.03,
      y: l2Y + 0.4,
      w: hephW - 0.06,
      h: 0.24,
      fontFace: FONT_ZH,
      fontSize: 8.0,
      bold: true,
      color: PAL.amberDeep,
      align: "center",
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(hephLine3, {
      x: hephX + 0.02,
      y: l2Y + 0.68,
      w: hephW - 0.04,
      h: 0.24,
      fontFace: FONT_EN,
      fontSize: hephLine3Size,
      color: PAL.muted,
      align: "center",
      valign: "middle",
      margin: 0,
    });

    // Vertical Red Dashed Physical Firewall between Hephaestus stack and Argus
    addLineSeg(wallX, l2Y - 0.06, wallX, l2Y + l2H + stackDy * 2 + 0.04, {
      color: PAL.red,
      pt: 2.1,
      dash: "dash",
    });

    // Argus Independent Verification (with VisionQA)
    s.addShape(SH.ROUNDED_RECTANGLE, {
      x: argusX,
      y: l2Y,
      w: argusW,
      h: l2H,
      rectRadius: 0.06,
      fill: { color: PAL.greenSoft },
      line: { color: PAL.green, pt: 1.25 },
    });
    s.addText("Argus 独立验货", {
      x: argusX + 0.03,
      y: l2Y + 0.1,
      w: argusW - 0.06,
      h: 0.28,
      fontFace: FONT_ZH,
      fontSize: 9.4,
      bold: true,
      color: PAL.green,
      align: "center",
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText("百眼巨人 · 真机盲审", {
      x: argusX + 0.02,
      y: l2Y + 0.4,
      w: argusW - 0.04,
      h: 0.26,
      fontFace: FONT_ZH,
      fontSize: 7.3,
      bold: true,
      color: PAL.text,
      align: "center",
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText("VisionQA · 证据包", {
      x: argusX + 0.03,
      y: l2Y + 0.7,
      w: argusW - 0.06,
      h: 0.24,
      fontFace: FONT_ZH,
      fontSize: 7.8,
      color: PAL.green,
      align: "center",
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
  };

  // ---- Project A: Hermes A -> Council (on-demand) -> Hephaestus | Red Wall | Argus ----
  const hAX = projA.x + 0.1; // 2.20
  const hAW = projA.w - 0.2; // 3.80
  s.addShape(SH.ROUNDED_RECTANGLE, {
    x: hAX,
    y: l1Y,
    w: hAW,
    h: l1H,
    rectRadius: 0.06,
    fill: { color: "FFFFFF" },
    line: { color: PAL.muted, pt: 1.05 },
  });
  s.addText("Hermes（信使神）· 项目 A · BlackNote", {
    x: hAX + 0.06,
    y: l1Y + 0.08,
    w: hAW - 0.12,
    h: 0.3,
    fontFace: FONT_ZH,
    fontSize: 10.4,
    bold: true,
    color: PAL.text,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("项目路由与动态编排（多工作流 / Skill / 并发 Worker）", {
    x: hAX + 0.04,
    y: l1Y + 0.4,
    w: hAW - 0.08,
    h: 0.26,
    fontFace: FONT_ZH,
    fontSize: 8.0,
    color: PAL.muted,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Project A L2 cards: Council (1.03) + gap(0.14) + Hephaestus(1.33) + wallGap(0.28) + Argus(1.14) = 3.92
  const aCouncilX = projA.x; // 2.10
  const aCouncilW = 1.03;
  const aCouncilCx = aCouncilX + aCouncilW / 2; // 2.615
  const aHephX = aCouncilX + aCouncilW + 0.14; // 3.27
  const aHephW = 1.33;
  const aArgusX = aHephX + aHephW + 0.28; // 4.88
  const aArgusW = 1.14;
  const aArgusCx = aArgusX + aArgusW / 2; // 5.45

  // Fork from Hermes A: dashed amber -> Council, solid green -> Argus
  addLineSeg(projA.cx, l1Y + l1H, projA.cx, bus2Y, { color: PAL.muted, pt: 1.3 });
  addLineSeg(aCouncilCx, bus2Y, projA.cx, bus2Y, { color: PAL.amber, pt: 1.35, dash: "dash" });
  addLineSeg(projA.cx, bus2Y, aArgusCx, bus2Y, { color: PAL.green, pt: 1.3 });
  addLineSeg(aCouncilCx, bus2Y, aCouncilCx, l2Y - 0.02, {
    color: PAL.amber,
    pt: 1.35,
    dash: "dash",
    endArrow: "triangle",
  });
  addLineSeg(aArgusCx, bus2Y, aArgusCx, l2Y - 0.02, {
    color: PAL.green,
    pt: 1.3,
    endArrow: "triangle",
  });

  // Routing hint above bus2Y (clear of vertical trunk at x = 4.06)
  s.addText("按需对齐 + 多 Worker 编排", {
    x: projA.x + 0.04,
    y: l1Y + l1H + 0.03,
    w: projA.cx - projA.x - 0.12,
    h: 0.22,
    fontFace: FONT_ZH,
    fontSize: 8.0,
    bold: true,
    color: PAL.amberDeep,
    align: "right",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Council Card (on-demand under Hermes A)
  s.addShape(SH.ROUNDED_RECTANGLE, {
    x: aCouncilX,
    y: l2Y,
    w: aCouncilW,
    h: l2H,
    rectRadius: 0.06,
    fill: { color: "FFF9EF" },
    line: { color: PAL.amber, pt: 1.2, dashType: "dash" },
  });
  s.addText("Council", {
    x: aCouncilX + 0.04,
    y: l2Y + 0.1,
    w: aCouncilW - 0.08,
    h: 0.28,
    fontFace: FONT_EN,
    fontSize: 10.2,
    bold: true,
    color: PAL.amberDeep,
    align: "center",
    valign: "middle",
    margin: 0,
  });
  s.addText("众神议会 · 按需", {
    x: aCouncilX + 0.02,
    y: l2Y + 0.4,
    w: aCouncilW - 0.04,
    h: 0.26,
    fontFace: FONT_ZH,
    fontSize: 7.6,
    bold: true,
    color: PAL.amberDeep,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("四席需求辩论", {
    x: aCouncilX + 0.03,
    y: l2Y + 0.7,
    w: aCouncilW - 0.06,
    h: 0.24,
    fontFace: FONT_ZH,
    fontSize: 7.8,
    color: PAL.muted,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Short amber arrow: Council -> Hephaestus
  addLineSeg(aCouncilX + aCouncilW + 0.03, l2MidY, aHephX - 0.03, l2MidY, {
    color: PAL.amber,
    pt: 1.5,
    endArrow: "triangle",
  });

  renderHephAndArgus(aHephX, aHephW, aArgusX, aArgusW, "craft · DiffGate", 7.8);

  // ---- Project B: Hermes B -> Hephaestus (×N) | Red Wall | Argus (skip Council) ----
  const hBX = projB.x; // 6.18
  const hBW = projB.w; // 2.86
  s.addShape(SH.ROUNDED_RECTANGLE, {
    x: hBX,
    y: l1Y,
    w: hBW,
    h: l1H,
    rectRadius: 0.06,
    fill: { color: "FFFFFF" },
    line: { color: PAL.muted, pt: 1.05 },
  });
  s.addText("Hermes（信使神）· 项目 B · Atlas", {
    x: hBX + 0.04,
    y: l1Y + 0.08,
    w: hBW - 0.08,
    h: 0.3,
    fontFace: FONT_ZH,
    fontSize: 9.6,
    bold: true,
    color: PAL.text,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("项目路由与动态编排（多工作流 / Skill / 并发）", {
    x: hBX + 0.02,
    y: l1Y + 0.4,
    w: hBW - 0.04,
    h: 0.26,
    fontFace: FONT_ZH,
    fontSize: 7.0,
    color: PAL.muted,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Project B L2 cards: Hephaestus(1.38) + wallGap(0.29) + Argus(1.19) = 2.86
  const bHephX = projB.x; // 6.18
  const bHephW = 1.38;
  const bHephCx = bHephX + bHephW / 2; // 6.87
  const bArgusX = bHephX + bHephW + 0.29; // 7.85
  const bArgusW = 1.19;
  const bArgusCx = bArgusX + bArgusW / 2; // 8.445

  // Fork from Hermes B: solid muted -> Hephaestus, solid green -> Argus
  addLineSeg(projB.cx, l1Y + l1H, projB.cx, bus2Y, { color: PAL.muted, pt: 1.3 });
  addLineSeg(bHephCx, bus2Y, projB.cx, bus2Y, { color: PAL.muted, pt: 1.3 });
  addLineSeg(projB.cx, bus2Y, bArgusCx, bus2Y, { color: PAL.green, pt: 1.3 });
  addLineSeg(bHephCx, bus2Y, bHephCx, l2Y - 0.02, {
    color: PAL.muted,
    pt: 1.3,
    endArrow: "triangle",
  });
  addLineSeg(bArgusCx, bus2Y, bArgusCx, l2Y - 0.02, {
    color: PAL.green,
    pt: 1.3,
    endArrow: "triangle",
  });

  // Routing hint centered across trunk with clean bg backing (zero line-through-text)
  s.addShape(SH.RECTANGLE, {
    x: projB.x + 0.14,
    y: l1Y + l1H + 0.04,
    w: projB.w - 0.28,
    h: 0.2,
    fill: { color: PAL.bg },
    line: { color: PAL.bg, pt: 0 },
  });
  s.addText("跳过 Council · 按需选 Skill / 工作流", {
    x: projB.x + 0.06,
    y: l1Y + l1H + 0.03,
    w: projB.w - 0.12,
    h: 0.22,
    fontFace: FONT_ZH,
    fontSize: 7.8,
    color: PAL.muted,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  renderHephAndArgus(bHephX, bHephW, bArgusX, bArgusW, "bugfix · arena · hillclimb", 7.2);

  // L1 Right Dashed Extension Block: ··· 项目 N
  s.addShape(SH.ROUNDED_RECTANGLE, {
    x: projN.x,
    y: l1Y,
    w: projN.w,
    h: l1H,
    rectRadius: 0.06,
    fill: { color: PAL.bg },
    line: { color: PAL.faint, pt: 1.1, dashType: "dash" },
  });
  s.addText("··· 项目 N", {
    x: projN.x + 0.02,
    y: l1Y + 0.1,
    w: projN.w - 0.04,
    h: 0.28,
    fontFace: FONT_ZH,
    fontSize: 8.8,
    bold: true,
    color: PAL.muted,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("按需扩展", {
    x: projN.x + 0.02,
    y: l1Y + 0.42,
    w: projN.w - 0.04,
    h: 0.24,
    fontFace: FONT_ZH,
    fontSize: 8.1,
    color: PAL.faint,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // L2 Centered Red Firewall Conclusion Line
  s.addText("红线物理分权（系统只读沙盒隔离）：写代码的人绝不自评，2 轮不过自动止损交人拍板", {
    x: treeX,
    y: 5.64,
    w: treeW,
    h: 0.34,
    fontFace: FONT_ZH,
    fontSize: 10.3,
    bold: true,
    color: PAL.red,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // ---- Bottom Full-Width Bar: Nyx Cross-Round Evolution Base ----
  const nyxY = 6.18;
  const nyxH = 0.6;
  const nyxMidY = nyxY + nyxH / 2;
  s.addShape(SH.ROUNDED_RECTANGLE, {
    x: treeX,
    y: nyxY,
    w: treeW,
    h: nyxH,
    rectRadius: 0.06,
    fill: { color: PAL.greenSoft },
    line: { color: PAL.green, pt: 1.25 },
  });
  s.addText(
    [
      {
        text: "Nyx（黑夜幕后之神 · 跨轮记忆底座）  ",
        options: { fontFace: FONT_ZH, fontSize: 10.6, bold: true, color: PAL.green },
      },
      {
        text: "纯本地 Markdown · 按项目隔离 · 仅沉淀真实踩坑教训 · 按层自动注入",
        options: { fontFace: FONT_ZH, fontSize: 8.8, color: PAL.text },
      },
    ],
    {
      x: treeX + 0.12,
      y: nyxY,
      w: treeW - 0.24,
      h: nyxH,
      align: "center",
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );

  // Left Green Dashed Polyline Return Arrow: Nyx left edge -> up dedicated lane -> L1 Hermes A left edge
  addLineSeg(treeX, nyxMidY, nyxLaneX, nyxMidY, { color: PAL.green, pt: 1.6, dash: "dash" });
  addLineSeg(nyxLaneX, nyxMidY, nyxLaneX, l1MidY, { color: PAL.green, pt: 1.6, dash: "dash" });
  addLineSeg(nyxLaneX, l1MidY, hAX - 0.02, l1MidY, {
    color: PAL.green,
    pt: 1.6,
    dash: "dash",
    endArrow: "triangle",
  });

  // ---- Rightmost Vertical Axis (~21% CW): Information Attenuation Funnel ----
  const axisDivX = 10.0;
  const axisX = 10.12;
  const axisW = MX + CW - axisX; // 2.533
  addVLine(s, axisDivX, 1.4, 5.4, PAL.hairline, 0.014);

  s.addText("信息量逐层衰减", {
    x: axisX,
    y: 1.38,
    w: axisW,
    h: 0.34,
    fontFace: FONT_ZH,
    fontSize: 12,
    bold: true,
    color: PAL.amberDeep,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Funnel column on left of axis (ZERO text inside x = 10.12 .. 10.78)
  const funnelX = axisX;
  const funnelW = 0.62;
  const funnelTopY = 1.88;
  const funnelH = 3.64;
  const funnelCx = funnelX + funnelW / 2; // 10.43

  // Upward-narrowing trapezoid (wide at L2 bottom, narrow at L0 top)
  s.addShape(SH.TRAPEZOID, {
    x: funnelX,
    y: funnelTopY,
    w: funnelW,
    h: funnelH,
    fill: { color: PAL.surfaceWarm },
    line: { color: PAL.amber, pt: 0.6, transparency: 55 },
  });
  // Centered upward amber arrow inside trapezoid
  addLineSeg(funnelCx, funnelTopY + funnelH - 0.12, funnelCx, funnelTopY + 0.1, {
    color: PAL.amber,
    pt: 2.2,
    endArrow: "triangle",
  });

  // 3 Left-Aligned Attenuation Tiers (strictly right of funnel, zero overlap!)
  const tierX = axisX + funnelW + 0.14; // 10.88
  const tierW = MX + CW - tierX; // 1.773
  const tiers = [
    {
      y: l0Y + 0.02,
      head: "~5% 拍板信号",
      headCol: PAL.amberDeep,
      lines: ["1 句结论 · 绿/红牌"],
    },
    {
      y: l1Y + 0.04,
      head: "~15% 项目摘要",
      headCol: PAL.text,
      lines: ["脉冲进度 · 证据包"],
    },
    {
      y: l2Y + 0.06,
      head: "100% 原始细节",
      headCol: PAL.text,
      lines: ["工具/diff/实机截图", "默认沉底 · 按需下钻"],
    },
  ];
  tiers.forEach((t) => {
    s.addText(t.head, {
      x: tierX,
      y: t.y,
      w: tierW,
      h: 0.32,
      fontFace: FONT_ZH,
      fontSize: 12,
      bold: true,
      color: t.headCol,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    t.lines.forEach((ln, idx) => {
      s.addText(ln, {
        x: tierX,
        y: t.y + 0.34 + idx * 0.28,
        w: tierW,
        h: 0.26,
        fontFace: FONT_ZH,
        fontSize: idx === 0 ? 9.5 : 8.8,
        color: idx === 0 ? PAL.muted : PAL.faint,
        valign: "middle",
        margin: 0,
        lang: "zh-CN",
      });
    });
  });

  // Bottom-Right Dual-Pillar Legend Block (aligned with Nyx base)
  const legY = 5.72;
  const legH = 1.06;
  s.addShape(SH.ROUNDED_RECTANGLE, {
    x: axisX,
    y: legY,
    w: axisW,
    h: legH,
    rectRadius: 0.06,
    fill: { color: PAL.surface },
    line: { color: PAL.hairline, pt: 0.8 },
  });

  // Pillar 1 legend
  s.addShape(SH.OVAL, {
    x: axisX + 0.14,
    y: legY + 0.16,
    w: 0.1,
    h: 0.1,
    fill: { color: PAL.amber },
    line: { type: "none" },
  });
  s.addText("支柱 1 · 架构降噪", {
    x: axisX + 0.3,
    y: legY + 0.08,
    w: axisW - 0.38,
    h: 0.24,
    fontFace: FONT_ZH,
    fontSize: 10,
    bold: true,
    color: PAL.amberDeep,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("自底向上压缩噪音", {
    x: axisX + 0.3,
    y: legY + 0.31,
    w: axisW - 0.38,
    h: 0.22,
    fontFace: FONT_ZH,
    fontSize: 8.8,
    color: PAL.muted,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Pillar 2 legend
  s.addShape(SH.OVAL, {
    x: axisX + 0.14,
    y: legY + 0.65,
    w: 0.1,
    h: 0.1,
    fill: { color: PAL.green },
    line: { type: "none" },
  });
  s.addText("支柱 2 · 安心放手", {
    x: axisX + 0.3,
    y: legY + 0.57,
    w: axisW - 0.38,
    h: 0.24,
    fontFace: FONT_ZH,
    fontSize: 10,
    bold: true,
    color: PAL.green,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("红线分权 + 独立验货", {
    x: axisX + 0.3,
    y: legY + 0.8,
    w: axisW - 0.38,
    h: 0.22,
    fontFace: FONT_ZH,
    fontSize: 8.8,
    color: PAL.muted,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
}

// ============================================================================
// P4 · Highlight 1A · Olympus Council 机制架构 — Asymmetric 4-Step Editorial Flow
// ============================================================================
{
  const s = newSlide(4);
  addHeader(
    s,
    4,
    "03 · HIGHLIGHT 1A · COUNCIL MECHANISM",
    "Olympus Council：100% 聊产品规则，0% 提前扯技术实现"
  );

  // Top Restraint Iron-Rule Strip (flat surface + left amber bar, ZERO heavy box border)
  s.addShape(SH.RECTANGLE, {
    x: MX,
    y: 1.44,
    w: CW,
    h: 0.56,
    fill: { color: PAL.surfaceWarm },
    line: { type: "none" },
  });
  addVLine(s, MX, 1.44, 0.56, PAL.amber, 0.065);
  s.addText(
    [
      {
        text: "源码硬禁令",
        options: { fontFace: FONT_ZH, fontSize: 14.5, bold: true, color: PAL.amberDeep },
      },
      {
        text: "   ｜   禁止在需求阶段提 API / 数据库 / 协议 / 代码技巧，逼迫讨论留在产品与体验",
        options: { fontFace: FONT_ZH, fontSize: 14, color: PAL.text },
      },
    ],
    {
      x: MX + 0.24,
      y: 1.44,
      w: CW - 0.36,
      h: 0.56,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );

  // Asymmetric 4-step horizontal editorial flow (light tonal tiers + arrows + hairlines, NO uniform card grid!)
  const flowY = 2.24;
  const flowH = 4.46;
  const arrowGap = 0.38;
  const w1 = 1.94;
  const w2 = 4.12;
  const w3 = 2.30;
  const w4 = CW - w1 - w2 - w3 - arrowGap * 3; // 2.473

  const x1 = MX;
  const x2 = x1 + w1 + arrowGap;
  const x3 = x2 + w2 + arrowGap;
  const x4 = x3 + w3 + arrowGap;

  // Clean directional flow arrows between steps (generous breathing room on both sides)
  [x1 + w1, x2 + w2, x3 + w3].forEach((ax) => {
    s.addText("→", {
      x: ax,
      y: flowY + 0.45,
      w: arrowGap,
      h: 0.42,
      fontFace: FONT_EN,
      fontSize: 15.5,
      bold: true,
      color: PAL.amber,
      align: "center",
      valign: "middle",
      margin: 0,
    });
  });

  // ---- Step 1 · Captain 拆题 (Open canvas, whisper top bar) ----
  addHLine(s, x1, flowY, w1, PAL.muted, 0.036);
  s.addText("STEP 1", {
    x: x1,
    y: flowY + 0.16,
    w: w1,
    h: 0.28,
    fontFace: FONT_EN,
    fontSize: 12,
    bold: true,
    color: PAL.muted,
    valign: "middle",
    margin: 0,
  });
  s.addText("Captain 拆题", {
    x: x1,
    y: flowY + 0.46,
    w: w1,
    h: 0.42,
    fontFace: FONT_ZH,
    fontSize: 17.5,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  addHLine(s, x1, flowY + 0.98, w1, PAL.hairline, 0.014);

  s.addText("挑出 2–4 个\n最尖锐模糊点", {
    x: x1,
    y: flowY + 1.20,
    w: w1,
    h: 0.72,
    fontFace: FONT_ZH,
    fontSize: 14.5,
    bold: true,
    color: PAL.text,
    lineSpacingMultiple: 1.35,
    valign: "top",
    margin: 0,
    lang: "zh-CN",
  });
  addHLine(s, x1, flowY + 2.12, w1 * 0.55, PAL.hairline, 0.012);
  s.addText("派发互不重叠镜头，\n防三席各说各话", {
    x: x1,
    y: flowY + 2.30,
    w: w1,
    h: 0.74,
    fontFace: FONT_ZH,
    fontSize: 13.5,
    color: PAL.muted,
    lineSpacingMultiple: 1.38,
    valign: "top",
    margin: 0,
    lang: "zh-CN",
  });

  // ---- Step 2 · 三席正交背靠背（Visual Focal Point: Soft Warm Stone Surface, ZERO outer border） ----
  s.addShape(SH.RECTANGLE, {
    x: x2,
    y: flowY,
    w: w2,
    h: flowH,
    fill: { color: PAL.surface },
    line: { type: "none" },
  });
  addHLine(s, x2, flowY, w2, PAL.amber, 0.055);

  const s2Pad = 0.24;
  const s2InW = w2 - s2Pad * 2; // 3.82
  s.addText("STEP 2 · 并行独立", {
    x: x2 + s2Pad,
    y: flowY + 0.16,
    w: s2InW,
    h: 0.28,
    fontFace: FONT_ZH,
    fontSize: 12,
    bold: true,
    color: PAL.amber,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("三席正交背靠背", {
    x: x2 + s2Pad,
    y: flowY + 0.46,
    w: s2InW,
    h: 0.42,
    fontFace: FONT_ZH,
    fontSize: 18.5,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  addHLine(s, x2 + s2Pad, flowY + 0.98, s2InW, PAL.hairline, 0.014);

  const seats = [
    {
      role: "Researcher",
      tag: "事实与路径",
      desc: "摸清现有系统能力与真实用户路径",
      bound: null,
      accent: PAL.amber,
    },
    {
      role: "Logician",
      tag: "规则与权限",
      desc: "只审业务规则、权限与状态边界",
      bound: "不争值不值得做",
      accent: PAL.amber,
    },
    {
      role: "Critic",
      tag: "价值与减法",
      desc: "质疑值不值得做、砍鸡肋、提轻方案",
      bound: "不抠底层规则",
      accent: PAL.amberDeep,
    },
  ];
  const seatStartY = flowY + 1.08;
  const seatH = 1.10;
  seats.forEach((seat, idx) => {
    const sy = seatStartY + idx * seatH;
    if (idx > 0) {
      addHLine(s, x2 + s2Pad, sy, s2InW, PAL.hairline, 0.012);
    }
    s.addText(
      [
        {
          text: seat.role,
          options: { fontFace: FONT_EN, fontSize: 15, bold: true, color: seat.accent },
        },
        {
          text: `  ·  ${seat.tag}`,
          options: { fontFace: FONT_ZH, fontSize: 14, bold: true, color: PAL.text },
        },
      ],
      {
        x: x2 + s2Pad,
        y: sy + 0.12,
        w: s2InW,
        h: 0.34,
        valign: "middle",
        margin: 0,
        lang: "zh-CN",
      }
    );
    const descRuns = [
      {
        text: seat.desc,
        options: { fontFace: FONT_ZH, fontSize: 13.5, color: PAL.text },
      },
    ];
    if (seat.bound) {
      descRuns.push({
        text: `\n边界：${seat.bound}`,
        options: { fontFace: FONT_ZH, fontSize: 12.2, italic: true, color: PAL.muted },
      });
    }
    s.addText(descRuns, {
      x: x2 + s2Pad,
      y: sy + 0.48,
      w: s2InW,
      h: 0.56,
      lineSpacingMultiple: 1.3,
      valign: "top",
      margin: 0,
      lang: "zh-CN",
    });
  });

  // ---- Step 3 · 交叉质证辩论 (Open canvas, structured action grammar) ----
  addHLine(s, x3, flowY, w3, PAL.amberDeep, 0.036);
  s.addText("STEP 3", {
    x: x3,
    y: flowY + 0.16,
    w: w3,
    h: 0.28,
    fontFace: FONT_EN,
    fontSize: 12,
    bold: true,
    color: PAL.amberDeep,
    valign: "middle",
    margin: 0,
  });
  s.addText("交叉质证辩论", {
    x: x3,
    y: flowY + 0.46,
    w: w3,
    h: 0.42,
    fontFace: FONT_ZH,
    fontSize: 17.5,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  addHLine(s, x3, flowY + 0.98, w3, PAL.hairline, 0.014);

  s.addText("互读报告，强制使用\n4 个原语点名互怼：", {
    x: x3,
    y: flowY + 1.14,
    w: w3,
    h: 0.62,
    fontFace: FONT_ZH,
    fontSize: 13.5,
    color: PAL.muted,
    lineSpacingMultiple: 1.35,
    valign: "top",
    margin: 0,
    lang: "zh-CN",
  });

  const verbs = [
    { v: "challenge", zh: "正面质疑" },
    { v: "verify", zh: "事实核验" },
    { v: "refine", zh: "收紧边界" },
    { v: "agree", zh: "锁定共识" },
  ];
  verbs.forEach((item, idx) => {
    const vy = flowY + 1.90 + idx * 0.60;
    addVLine(s, x3, vy + 0.06, 0.34, idx === 0 ? PAL.amberDeep : PAL.amber, 0.032);
    s.addText(
      [
        {
          text: item.v,
          options: { fontFace: FONT_EN, fontSize: 13.5, bold: true, color: PAL.text },
        },
        {
          text: `  ·  ${item.zh}`,
          options: { fontFace: FONT_ZH, fontSize: 12.2, color: PAL.muted },
        },
      ],
      {
        x: x3 + 0.14,
        y: vy,
        w: w3 - 0.14,
        h: 0.46,
        valign: "middle",
        margin: 0,
        lang: "zh-CN",
      }
    );
  });

  // ---- Step 4 · Captain 分流收口 (Two clean tonal branches: Auto vs Human) ----
  addHLine(s, x4, flowY, w4, PAL.green, 0.055);
  s.addText("STEP 4 · 分流", {
    x: x4,
    y: flowY + 0.16,
    w: w4,
    h: 0.28,
    fontFace: FONT_ZH,
    fontSize: 12,
    bold: true,
    color: PAL.green,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("Captain 分流收口", {
    x: x4,
    y: flowY + 0.46,
    w: w4,
    h: 0.42,
    fontFace: FONT_ZH,
    fontSize: 17.5,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  addHLine(s, x4, flowY + 0.98, w4, PAL.hairline, 0.014);

  // Branch A: Objective bottom-line rules -> silent auto-close
  const b1Y = flowY + 1.18;
  const b1H = 1.44;
  s.addShape(SH.RECTANGLE, {
    x: x4,
    y: b1Y,
    w: w4,
    h: b1H,
    fill: { color: PAL.greenSoft },
    line: { type: "none" },
  });
  addVLine(s, x4, b1Y, b1H, PAL.green, 0.055);
  s.addText("客观底线规则", {
    x: x4 + 0.18,
    y: b1Y + 0.16,
    w: w4 - 0.28,
    h: 0.28,
    fontFace: FONT_ZH,
    fontSize: 12.5,
    bold: true,
    color: PAL.green,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("静默自动收口", {
    x: x4 + 0.18,
    y: b1Y + 0.50,
    w: w4 - 0.28,
    h: 0.36,
    fontFace: FONT_ZH,
    fontSize: 16,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("直接写入规格，不烦人类", {
    x: x4 + 0.18,
    y: b1Y + 0.92,
    w: w4 - 0.28,
    h: 0.32,
    fontFace: FONT_ZH,
    fontSize: 12.5,
    color: PAL.muted,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Branch B: Subjective product forks -> push 1-3 options to human
  const b2Y = b1Y + b1H + 0.28;
  const b2H = 1.56;
  s.addShape(SH.RECTANGLE, {
    x: x4,
    y: b2Y,
    w: w4,
    h: b2H,
    fill: { color: PAL.surfaceWarm },
    line: { type: "none" },
  });
  addVLine(s, x4, b2Y, b2H, PAL.amber, 0.055);
  s.addText("主观产品岔路（1–3 题）", {
    x: x4 + 0.18,
    y: b2Y + 0.16,
    w: w4 - 0.28,
    h: 0.28,
    fontFace: FONT_ZH,
    fontSize: 12.5,
    bold: true,
    color: PAL.amberDeep,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("做成选项推人拍板", {
    x: x4 + 0.18,
    y: b2Y + 0.50,
    w: w4 - 0.28,
    h: 0.36,
    fontFace: FONT_ZH,
    fontSize: 16,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("只把关键体验抉择留给人", {
    x: x4 + 0.18,
    y: b2Y + 0.94,
    w: w4 - 0.28,
    h: 0.36,
    fontFace: FONT_ZH,
    fontSize: 12.5,
    color: PAL.muted,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
}

// ============================================================================
// P5 · Highlight 1B · 真实案例主线 + 实机圆桌动图 (35% Left Flow + 62% Right GIF)
// ============================================================================
{
  const s = newSlide(5);
  addHeader(
    s,
    5,
    "04 · HIGHLIGHT 1B · REAL CASE STUDY",
    "BlackNote（技术笔记社区）通知中心：9 轮交叉制衡只留 3 题"
  );

  const leftW = 4.22; // ~35.2% of CW
  const gap = 0.32;
  const rightX = MX + leftW + gap;
  const rightW = CW - leftW - gap; // 7.433 (~62.1% of CW)

  // ---- Stage 1: Step 2 · 三席独立提案 (Clean open hairline block) ----
  addHLine(s, MX, 1.44, leftW, PAL.hairline, 0.014);
  s.addText("Step 2 · 三席独立提案", {
    x: MX,
    y: 1.50,
    w: leftW,
    h: 0.26,
    fontFace: FONT_ZH,
    fontSize: 13.0,
    bold: true,
    color: PAL.amber,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  const s2Moves = [
    { who: "Researcher", role: "（查代码现状）", msg: "删掉主评论，下面的回复也会一起被删" },
    { who: "Logician", role: "（找逻辑漏洞）", msg: "别人点赞后又取消，通知可能还显示未读" },
    { who: "Critic", role: "（砍多余功能）", msg: "建议不做定时刷新，也不做“单条标为已读”按钮" },
  ];
  s2Moves.forEach((m, i) => {
    const ry = 1.80 + i * 0.42;
    s.addText(
      [
        {
          text: m.who,
          options: { fontFace: FONT_EN, fontSize: 10.8, bold: true, color: PAL.text },
        },
        {
          text: m.role,
          options: { fontFace: FONT_ZH, fontSize: 10.6, color: PAL.faint },
        },
      ],
      {
        x: MX,
        y: ry,
        w: leftW,
        h: 0.19,
        valign: "middle",
        margin: 0,
        lang: "zh-CN",
      }
    );
    s.addText(m.msg, {
      x: MX,
      y: ry + 0.19,
      w: leftW,
      h: 0.20,
      fontFace: FONT_ZH,
      fontSize: 10.8,
      color: PAL.muted,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
  });

  // ---- Stage 2: Step 3 · 三席交叉辩论 (Core Highlight, soft stone surface + left amber bar) ----
  const st3Y = 3.12;
  const st3H = 2.66;
  s.addShape(SH.RECTANGLE, {
    x: MX,
    y: st3Y,
    w: leftW,
    h: st3H,
    fill: { color: PAL.surface },
    line: { type: "none" },
  });
  addVLine(s, MX, st3Y, st3H, PAL.amber, 0.055);

  const st3X = MX + 0.18;
  const st3W = leftW - 0.30; // 3.92
  s.addText("Step 3 · 关键交锋节选（共 9 轮）", {
    x: st3X,
    y: st3Y + 0.08,
    w: st3W,
    h: 0.26,
    fontFace: FONT_ZH,
    fontSize: 13.0,
    bold: true,
    color: PAL.amberDeep,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  const clashes = [
    {
      actor: "Critic 反驳 Logician",
      body: "不用记复杂状态——\n取消赞就减 1，减到 0 直接删掉这条通知",
      accent: PAL.amberDeep,
    },
    {
      actor: "Logician + Researcher 反驳 Critic",
      body: "“单条标为已读”不能砍——\n用户可能只想标已读，不想点进正文",
      accent: PAL.amber,
    },
    {
      actor: "Researcher 查源码定案",
      body: "删主评论既然会连带删回复，\n对应回复的通知也必须一起撤回",
      accent: PAL.green,
    },
  ];
  clashes.forEach((c, idx) => {
    const cy = st3Y + 0.40 + idx * 0.74;
    if (idx > 0) {
      addHLine(s, st3X, cy - 0.06, st3W, PAL.hairline, 0.01);
    }
    s.addText(c.actor, {
      x: st3X,
      y: cy,
      w: st3W,
      h: 0.20,
      fontFace: FONT_ZH,
      fontSize: 10.8,
      bold: true,
      color: c.accent,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(c.body, {
      x: st3X,
      y: cy + 0.21,
      w: st3W,
      h: 0.44,
      fontFace: FONT_ZH,
      fontSize: 10.9,
      color: PAL.text,
      lineSpacingMultiple: 1.24,
      valign: "top",
      margin: 0,
      lang: "zh-CN",
    });
  });

  // ---- Stage 3: Step 4 · 底部收口 ----
  addHLine(s, MX, 5.92, leftW, PAL.amber, 0.026);
  s.addText("Step 4 · 底部收口", {
    x: MX,
    y: 6.00,
    w: leftW,
    h: 0.25,
    fontFace: FONT_ZH,
    fontSize: 13.0,
    bold: true,
    color: PAL.green,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText(
    [
      {
        text: "9 轮辩论  →  ",
        options: { fontFace: FONT_ZH, fontSize: 12.2, bold: true, color: PAL.text },
      },
      {
        text: "自动收敛 4 条共识",
        options: { fontFace: FONT_ZH, fontSize: 12.2, bold: true, color: PAL.green },
      },
    ],
    {
      x: MX,
      y: 6.28,
      w: leftW,
      h: 0.24,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );
  s.addText(
    [
      {
        text: "→  只留 ",
        options: { fontFace: FONT_ZH, fontSize: 12.2, color: PAL.text },
      },
      {
        text: "3 道产品选择题",
        options: { fontFace: FONT_ZH, fontSize: 12.2, bold: true, color: PAL.amberDeep },
      },
      {
        text: "，5 秒拍板",
        options: { fontFace: FONT_ZH, fontSize: 12.2, color: PAL.text },
      },
    ],
    {
      x: MX,
      y: 6.54,
      w: leftW,
      h: 0.24,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );

  // Right Hero (~62%): Looping GIF (960x600, 12.4s exact), flush right
  addCleanMedia(s, "loop-council-theater.gif", rightX, 1.44, rightW, 5.36, {
    isLoop: true,
    hAlign: "right",
    caption: "四席圆桌议事席：侧栏顺序冒泡辩论，主框保持干净（12.4s）",
    captionSize: 12.5,
    captionColor: PAL.text,
    pad: 0.04,
  });
}

// ============================================================================
// P6 · Highlight 2A · 多场景成熟工作流与动态编排 — Panoramic L2 GIF + Bare 4-Col Hairline Taxonomy
// ============================================================================
{
  const s = newSlide(6);
  addHeader(
    s,
    6,
    "05 · HIGHLIGHT 2A · WORKFLOW ORCHESTRATION",
    "多场景成熟工作流：按任务动态选路，不一套 Prompt 走天下"
  );

  // Top Panoramic Animated Stage (980x460, aspect 2.130)
  addCleanMedia(s, "loop-l2-cockpit.gif", MX, 1.36, CW, 3.74, {
    isLoop: true,
    caption: "L2 实机编排轨迹：按需下钻看任务拆解、工具流与多轮验货（7.0s）",
    captionColor: PAL.text,
    captionAlign: "center",
    pad: 0.04,
  });

  // Subtle horizontal divider + quiet routing lead-in line
  addHLine(s, MX, 5.19, CW, PAL.hairline, 0.014);
  s.addText(
    [
      {
        text: "Hermes（信使路由）按需动态选路",
        options: { fontFace: FONT_ZH, fontSize: 12.5, bold: true, color: PAL.amberDeep },
      },
      {
        text: "   ·   12 条内置成熟工作流 + ",
        options: { fontFace: FONT_ZH, fontSize: 12.5, color: PAL.muted },
      },
      {
        text: "pstack",
        options: { fontFace: FONT_EN, fontSize: 12.5, bold: true, color: PAL.text },
      },
      {
        text: " 技能库，覆盖全研发场景",
        options: { fontFace: FONT_ZH, fontSize: 12.5, color: PAL.muted },
      },
    ],
    {
      x: MX,
      y: 5.25,
      w: CW,
      h: 0.28,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );

  // Bottom: 4 frameless hairline columns (4 × 3 = 12 workflows, 1:1 with src/olympus/graph/workflows/*.yaml)
  const wfGroups = [
    {
      title: "对齐与设计",
      accent: PAL.amber,
      width: 3.32,
      items: [
        ["spec_deliberate", "四席需求对齐"],
        ["product_blueprint", "产品架构蓝图"],
        ["deliberative_blueprint", "议事架构蓝图"],
      ],
    },
    {
      title: "工程主力",
      accent: PAL.amberDeep,
      width: 2.72,
      items: [
        ["pstack_craft", "全功能交付"],
        ["pstack_bugfix", "定点修补"],
        ["repo_fast_patch", "极速小修"],
      ],
    },
    {
      title: "探索与调优",
      accent: PAL.green,
      width: 2.8,
      items: [
        ["pstack_arena", "双方案赛马"],
        ["pstack_hillclimb", "基准爬坡"],
        ["direct_agent", "直连探索"],
      ],
    },
    {
      title: "全链路排查",
      accent: PAL.muted,
      width: 3.133,
      items: [
        ["full_sdlc_tdd", "完整 TDD"],
        ["full_sdlc_tdd_review", "审评版 TDD"],
        ["investigate", "只读归因"],
      ],
    },
  ];

  const rowTop = 5.6;
  let colCursor = MX;
  wfGroups.forEach((g, idx) => {
    const cx = colCursor;
    const cw = g.width;
    colCursor += cw;
    if (idx > 0) {
      addVLine(s, cx, rowTop + 0.04, 1.18, PAL.hairline, 0.012);
    }
    const padL = idx === 0 ? 0 : 0.16;
    const innerW = cw - padL - 0.1;

    // Tiny accent tick + category title
    addHLine(s, cx + padL, rowTop, 0.42, g.accent, 0.032);
    s.addText(g.title, {
      x: cx + padL,
      y: rowTop + 0.07,
      w: innerW,
      h: 0.28,
      fontFace: FONT_ZH,
      fontSize: 13.5,
      bold: true,
      color: PAL.text,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });

    // Workflow items stacked cleanly with crisp typographic contrast
    const itemStartY = rowTop + 0.39;
    const itemStep = 0.275;
    g.items.forEach(([wfName, desc], r) => {
      s.addText(
        [
          {
            text: wfName,
            options: { fontFace: FONT_EN, fontSize: 10.6, bold: true, color: PAL.amberDeep },
          },
          {
            text: `  ${desc}`,
            options: { fontFace: FONT_ZH, fontSize: 10.6, color: PAL.muted },
          },
        ],
        {
          x: cx + padL,
          y: itemStartY + r * itemStep,
          w: innerW,
          h: 0.25,
          valign: "middle",
          margin: 0,
          lang: "zh-CN",
        }
      );
    });
  });
}

// ============================================================================
// P7 · Highlight 2B · 渐进式白盒可观测 — 2-Anchor Takeaway + L0 Hero (64%) & White-Box Drawer (33%)
// ============================================================================
{
  const s = newSlide(7);
  addHeader(
    s,
    7,
    "06 · HIGHLIGHT 2B · WHITE-BOX OBSERVABILITY",
    "渐进式白盒可观测：省注意力绝不等于做黑盒"
  );

  // Top Dual Editorial Anchors (lean, direct, ZERO card boxes!)
  addVLine(s, MX, 1.43, 0.26, PAL.amber, 0.05);
  s.addText(
    [
      {
        text: "平时看 L0（零打扰）：",
        options: { fontFace: FONT_ZH, fontSize: 14.5, bold: true, color: PAL.amberDeep },
      },
      {
        text: "顶栏脉冲确认活着 · 极简绿灯交付收据确认放心，底层编排全收进详情页",
        options: { fontFace: FONT_ZH, fontSize: 14.2, color: PAL.text },
      },
    ],
    {
      x: MX + 0.16,
      y: 1.39,
      w: CW - 0.16,
      h: 0.34,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );

  addVLine(s, MX, 1.81, 0.26, PAL.green, 0.05);
  s.addText(
    [
      {
        text: "随时下钻 L1/L2（全白盒）：",
        options: { fontFace: FONT_ZH, fontSize: 14.5, bold: true, color: PAL.green },
      },
      {
        text: "拓扑、工具瀑布、Token 账本、事件流与故障复盘游标完整可审计",
        options: { fontFace: FONT_ZH, fontSize: 14.2, color: PAL.text },
      },
    ],
    {
      x: MX + 0.16,
      y: 1.77,
      w: CW - 0.16,
      h: 0.34,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );

  // Asymmetric Primary (64%) vs Secondary (33%) visual hierarchy (zero competing equal tiles!)
  const gap = 0.34;
  const heroW = 7.62;
  const subW = CW - heroW - gap; // 4.013

  addCleanMedia(s, "l0-workbench-v06.png", MX, 2.22, heroW, 4.62, {
    hAlign: "left",
    caption: "L0 极简主台：无边界顶栏脉冲 · 极简绿灯交付收据",
    captionBold: true,
    captionColor: PAL.text,
    captionAlign: "left",
    pad: 0.04,
  });

  // Right secondary drill-down preview, intentionally smaller & visually quieter
  addCleanMedia(s, "verify-evidence-v06.png", MX + heroW + gap, 2.58, subW, 3.98, {
    hAlign: "right",
    caption: "按需展开：L1/L2 详情与白盒证据抽屉",
    captionColor: PAL.muted,
    captionSize: 12.5,
    pad: 0.04,
  });
}

// ============================================================================
// P8 · Highlight 3A · 零信任验证机制架构 — Clean Vector Architecture (Zero Jargon, Zero Overlap)
// ============================================================================
{
  const s = newSlide(8);
  addHeader(
    s,
    8,
    "07 · HIGHLIGHT 3A · ZERO-TRUST VERIFICATION",
    "零信任验证体系：开工锁考卷 · 沙盒按单真跑 · 代码核验实证"
  );

  // Local clean vector connector helper (consistent with P3)
  const addLineSeg = (x1, y1, x2, y2, opts = {}) => {
    const x = Math.min(x1, x2);
    const y = Math.min(y1, y2);
    const w = Math.abs(x2 - x1);
    const h = Math.abs(y2 - y1);
    const line = {
      color: opts.color || PAL.amber,
      pt: opts.pt ?? 1.4,
    };
    if (opts.dash) line.dashType = opts.dash;
    if (opts.beginArrow) line.beginArrowType = opts.beginArrow;
    if (opts.endArrow) line.endArrowType = opts.endArrow;
    s.addShape(SH.LINE, {
      x,
      y,
      w,
      h,
      flipH: x2 < x1,
      flipV: y2 < y1,
      line,
    });
  };

  // Horizontal layout coordinates (sum == CW = 11.973)
  const x1 = MX; // 0.680
  const w1 = 2.08; // 防线 1 · 冻结验货单
  const g1 = 0.66; // 只读参照虚线箭头
  const x2 = x1 + w1 + g1; // 3.420
  const w2 = 2.12; // 编码施工域 (Hephaestus)
  const gIso = 1.92; // 中央竖向隔离界 + 门禁小块
  const x3 = x2 + w2 + gIso; // 7.460
  const w3 = 2.48; // 防线 2 · Argus 独立验货域
  const g3 = 0.34; // 实线箭头
  const x4 = x3 + w3 + g3; // 10.280
  const w4 = MX + CW - x4; // 2.373 · 防线 3 · 确定性代码机械裁判

  const x1Mid = x1 + w1 / 2; // 1.720
  const x2Mid = x2 + w2 / 2; // 4.480
  const isoX = x2 + w2 + gIso / 2; // 6.500
  const x3Mid = x3 + w3 / 2; // 8.700
  const x4Mid = x4 + w4 / 2; // 11.466

  const boxY = 2.38;
  const boxH = 3.24; // bottom = 5.62
  const boxBottom = boxY + boxH;

  // ---- TOP TRACK: Amber solid locked-spec rail directly from Defense 1 -> Defense 2 ----
  const railY = 1.88;
  addLineSeg(x1Mid, boxY - 0.02, x1Mid, railY, { color: PAL.amber, pt: 1.8 });
  addLineSeg(x1Mid, railY, x3Mid, railY, { color: PAL.amber, pt: 1.8 });
  addLineSeg(x3Mid, railY, x3Mid, boxY - 0.03, {
    color: PAL.amber,
    pt: 1.8,
    endArrow: "triangle",
  });

  // Label cleanly masked on PAL.bg so the amber rail never cuts through text
  const railLabelW = 5.36;
  const railLabelX = (x1Mid + x3Mid) / 2 - railLabelW / 2;
  s.addShape(SH.ROUNDED_RECTANGLE, {
    x: railLabelX,
    y: 1.67,
    w: railLabelW,
    h: 0.4,
    rectRadius: 0.08,
    fill: { color: PAL.bg },
    line: { color: PAL.amber, pt: 0.9 },
  });
  s.addText("开工前冻结 · AcceptanceSpec (SHA-256) 直通右侧", {
    x: railLabelX + 0.08,
    y: 1.68,
    w: railLabelW - 0.16,
    h: 0.38,
    fontFace: FONT_ZH,
    fontSize: 12,
    bold: true,
    color: PAL.amberDeep,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // ---- BLOCK 1: 防线 1 · 锁定考卷 ----
  s.addShape(SH.ROUNDED_RECTANGLE, {
    x: x1,
    y: boxY,
    w: w1,
    h: boxH,
    rectRadius: 0.05,
    fill: { color: PAL.surfaceWarm },
    line: { color: PAL.amber, pt: 1.2 },
  });
  s.addText("锁定考卷", {
    x: x1 + 0.14,
    y: boxY + 0.24,
    w: w1 - 0.28,
    h: 0.24,
    fontFace: FONT_ZH,
    fontSize: 10.5,
    bold: true,
    color: PAL.amber,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("防线 1 · 冻结验货单", {
    x: x1 + 0.14,
    y: boxY + 0.52,
    w: w1 - 0.28,
    h: 0.36,
    fontFace: FONT_ZH,
    fontSize: 13.0,
    bold: true,
    color: PAL.amberDeep,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  addHLine(s, x1 + 0.14, boxY + 1.00, w1 - 0.28, PAL.hairline, 0.012);
  s.addText("需求对齐即冻结\n\n禁事后倒推标准", {
    x: x1 + 0.14,
    y: boxY + 1.38,
    w: w1 - 0.28,
    h: 1.28,
    fontFace: FONT_ZH,
    fontSize: 12.2,
    color: PAL.text,
    lineSpacingMultiple: 1.35,
    valign: "top",
    margin: 0,
    lang: "zh-CN",
  });

  // ---- CONNECTOR 1 -> 2: Dashed Read-Only Reference ----
  const midY = 3.96;
  addLineSeg(x1 + w1 + 0.04, midY, x2 - 0.04, midY, {
    color: PAL.muted,
    pt: 1.3,
    dash: "dash",
    endArrow: "triangle",
  });
  s.addText("只读参照", {
    x: x1 + w1 - 0.04,
    y: midY - 0.34,
    w: g1 + 0.08,
    h: 0.28,
    fontFace: FONT_ZH,
    fontSize: 10.5,
    bold: true,
    color: PAL.muted,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // ---- BLOCK 2: 编码域 (Hephaestus) ----
  s.addShape(SH.ROUNDED_RECTANGLE, {
    x: x2,
    y: boxY,
    w: w2,
    h: boxH,
    rectRadius: 0.05,
    fill: { color: PAL.surface },
    line: { color: PAL.hairline, pt: 1.1 },
  });
  s.addText("编码域", {
    x: x2 + 0.14,
    y: boxY + 0.16,
    w: w2 - 0.28,
    h: 0.22,
    fontFace: FONT_ZH,
    fontSize: 10.2,
    bold: true,
    color: PAL.muted,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText(
    [
      {
        text: "Hephaestus\n",
        options: { fontFace: FONT_EN, fontSize: 12.2, bold: true, color: PAL.text },
      },
      {
        text: "（工匠神 · 编码施工）",
        options: { fontFace: FONT_ZH, fontSize: 10.0, bold: true, color: PAL.amberDeep },
      },
    ],
    {
      x: x2 + 0.12,
      y: boxY + 0.4,
      w: w2 - 0.24,
      h: 0.56,
      valign: "middle",
      lineSpacingMultiple: 1.12,
      margin: 0,
      lang: "zh-CN",
    }
  );
  addHLine(s, x2 + 0.14, boxY + 1.00, w2 - 0.28, PAL.hairline, 0.012);
  s.addText(
    [
      { text: "隔离 ", options: { fontFace: FONT_ZH, fontSize: 12.0, color: PAL.text } },
      { text: "worktree", options: { fontFace: FONT_EN, fontSize: 11.5, bold: true, color: PAL.text } },
      { text: " 写代码", options: { fontFace: FONT_ZH, fontSize: 12.0, color: PAL.text } },
    ],
    {
      x: x2 + 0.14,
      y: boxY + 1.38,
      w: w2 - 0.28,
      h: 0.44,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );

  // Explicit prohibition sub-block inside coding domain
  s.addShape(SH.ROUNDED_RECTANGLE, {
    x: x2 + 0.12,
    y: boxY + 2.12,
    w: w2 - 0.24,
    h: 0.74,
    rectRadius: 0.04,
    fill: { color: PAL.redSoft },
    line: { color: PAL.red, pt: 0.85 },
  });
  s.addText("验货单只读 · 严禁自评", {
    x: x2 + 0.14,
    y: boxY + 2.13,
    w: w2 - 0.28,
    h: 0.72,
    fontFace: FONT_ZH,
    fontSize: 11.0,
    bold: true,
    color: PAL.red,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // ---- CENTER VERTICAL DASHED ISOLATION BOUNDARY + 2-LINE LABELS ----
  const gateW = 1.62;
  const gateX = isoX - gateW / 2;
  const gateY = 2.96;
  const gateH = 0.78;
  const isoNoteY = 4.18;
  const isoNoteH = 0.78;

  // Vertical red dashed boundary segments (bounded within main flow height)
  addLineSeg(isoX, boxY, isoX, gateY - 0.04, { color: PAL.red, pt: 1.6, dash: "dash" });
  addLineSeg(isoX, gateY + gateH + 0.03, isoX, isoNoteY - 0.03, { color: PAL.red, pt: 1.6, dash: "dash" });
  addLineSeg(isoX, isoNoteY + isoNoteH + 0.03, isoX, boxBottom, { color: PAL.red, pt: 1.6, dash: "dash" });

  // Horizontal pass-through arrows: Coding -> Gate -> Argus
  const passY = gateY + gateH / 2;
  addLineSeg(x2 + w2 + 0.03, passY, gateX - 0.03, passY, {
    color: PAL.text,
    pt: 1.35,
    endArrow: "triangle",
  });
  addLineSeg(gateX + gateW + 0.03, passY, x3 - 0.03, passY, {
    color: PAL.green,
    pt: 1.45,
    endArrow: "triangle",
  });

  // Line 1: 测试防作弊检查
  s.addShape(SH.ROUNDED_RECTANGLE, {
    x: gateX,
    y: gateY,
    w: gateW,
    h: gateH,
    rectRadius: 0.05,
    fill: { color: PAL.redSoft },
    line: { color: PAL.red, pt: 1.15 },
  });
  s.addText("测试防作弊检查", {
    x: gateX + 0.06,
    y: gateY + 0.02,
    w: gateW - 0.12,
    h: gateH - 0.04,
    fontFace: FONT_ZH,
    fontSize: 11.2,
    bold: true,
    color: PAL.red,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // Line 2: 空白会话 · 只读沙盒
  s.addShape(SH.ROUNDED_RECTANGLE, {
    x: gateX,
    y: isoNoteY,
    w: gateW,
    h: isoNoteH,
    rectRadius: 0.05,
    fill: { color: PAL.bg },
    line: { color: PAL.red, pt: 1.0, dashType: "dash" },
  });
  s.addText("空白会话 · 只读沙盒", {
    x: gateX + 0.06,
    y: isoNoteY + 0.02,
    w: gateW - 0.12,
    h: isoNoteH - 0.04,
    fontFace: FONT_ZH,
    fontSize: 10.6,
    bold: true,
    color: PAL.red,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  // ---- BLOCK 3: 防线 2 · Argus 独立验货 (Light Green Focus Box) ----
  s.addShape(SH.ROUNDED_RECTANGLE, {
    x: x3,
    y: boxY,
    w: w3,
    h: boxH,
    rectRadius: 0.05,
    fill: { color: PAL.greenSoft },
    line: { color: PAL.green, pt: 1.5 },
  });
  s.addText("独立验货域 · 防线 2", {
    x: x3 + 0.15,
    y: boxY + 0.16,
    w: w3 - 0.3,
    h: 0.22,
    fontFace: FONT_ZH,
    fontSize: 10.2,
    bold: true,
    color: PAL.green,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText(
    [
      {
        text: "Argus\n",
        options: { fontFace: FONT_EN, fontSize: 12.6, bold: true, color: PAL.green },
      },
      {
        text: "（百眼巨人 · 独立验货）",
        options: { fontFace: FONT_ZH, fontSize: 10.4, bold: true, color: PAL.green },
      },
    ],
    {
      x: x3 + 0.13,
      y: boxY + 0.4,
      w: w3 - 0.26,
      h: 0.56,
      valign: "middle",
      lineSpacingMultiple: 1.12,
      margin: 0,
      lang: "zh-CN",
    }
  );
  addHLine(s, x3 + 0.15, boxY + 1.00, w3 - 0.3, PAL.green, 0.012);

  const argusSteps = [
    ["① ", "按单独立真跑"],
    ["② ", "真服务 · 浏览器 + VisionQA"],
    ["③ ", "截图与日志落盘"],
  ];
  argusSteps.forEach(([num, body], idx) => {
    s.addText(
      [
        { text: num, options: { fontFace: FONT_ZH, fontSize: 10.6, bold: true, color: PAL.green } },
        { text: body, options: { fontFace: FONT_ZH, fontSize: 10.3, color: PAL.text } },
      ],
      {
        x: x3 + 0.14,
        y: boxY + 1.32 + idx * 0.58,
        w: w3 - 0.28,
        h: 0.44,
        lineSpacingMultiple: 1.25,
        valign: "middle",
        margin: 0,
        lang: "zh-CN",
      }
    );
  });

  // ---- CONNECTOR 3 -> 4: Solid Green Arrow ----
  addLineSeg(x3 + w3 + 0.03, midY, x4 - 0.03, midY, {
    color: PAL.green,
    pt: 1.5,
    endArrow: "triangle",
  });

  // ---- BLOCK 4: 防线 3 · 代码核验实证 ----
  s.addShape(SH.ROUNDED_RECTANGLE, {
    x: x4,
    y: boxY,
    w: w4,
    h: boxH,
    rectRadius: 0.05,
    fill: { color: "FFFFFF" },
    line: { color: PAL.amberDeep, pt: 1.4 },
  });
  s.addText("确定性核验", {
    x: x4 + 0.14,
    y: boxY + 0.24,
    w: w4 - 0.28,
    h: 0.24,
    fontFace: FONT_ZH,
    fontSize: 10.5,
    bold: true,
    color: PAL.amberDeep,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("防线 3 · 代码核验实证", {
    x: x4 + 0.14,
    y: boxY + 0.52,
    w: w4 - 0.28,
    h: 0.36,
    fontFace: FONT_ZH,
    fontSize: 12.6,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  addHLine(s, x4 + 0.14, boxY + 1.00, w4 - 0.28, PAL.hairline, 0.012);

  s.addText(
    [
      { text: "① ", options: { fontFace: FONT_ZH, fontSize: 11.6, bold: true, color: PAL.amberDeep } },
      { text: "不盲信 ", options: { fontFace: FONT_ZH, fontSize: 11.8, color: PAL.text } },
      { text: "Argus", options: { fontFace: FONT_EN, fontSize: 11.5, bold: true, color: PAL.text } },
    ],
    {
      x: x4 + 0.14,
      y: boxY + 1.32,
      w: w4 - 0.28,
      h: 0.42,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );
  s.addText(
    [
      { text: "② ", options: { fontFace: FONT_ZH, fontSize: 11.6, bold: true, color: PAL.amberDeep } },
      { text: "逐条核对磁盘文件", options: { fontFace: FONT_ZH, fontSize: 11.8, color: PAL.text } },
    ],
    {
      x: x4 + 0.14,
      y: boxY + 1.78,
      w: w4 - 0.28,
      h: 0.42,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );

  // Clean result badge at bottom of Defense 3
  s.addShape(SH.ROUNDED_RECTANGLE, {
    x: x4 + 0.12,
    y: boxY + 2.38,
    w: w4 - 0.24,
    h: 0.50,
    rectRadius: 0.04,
    fill: { color: PAL.greenSoft },
    line: { color: PAL.green, pt: 1.0 },
  });
  s.addText(
    [
      { text: "无实证降级", options: { fontFace: FONT_ZH, fontSize: 10.6, bold: true, color: PAL.red } },
      { text: " · ", options: { fontFace: FONT_ZH, fontSize: 10.6, bold: true, color: PAL.muted } },
      { text: "齐证放行", options: { fontFace: FONT_ZH, fontSize: 10.6, bold: true, color: PAL.green } },
    ],
    {
      x: x4 + 0.14,
      y: boxY + 2.39,
      w: w4 - 0.28,
      h: 0.48,
      align: "center",
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );

  // ---- BOTTOM RED DASHED REWORK LOOP: Argus & Referee -> Coding Domain ----
  const loopY = 6.10;
  addLineSeg(x3Mid, boxBottom + 0.02, x3Mid, loopY, { color: PAL.red, pt: 1.4, dash: "dash" });
  addLineSeg(x4Mid, boxBottom + 0.02, x4Mid, loopY, { color: PAL.red, pt: 1.4, dash: "dash" });
  addLineSeg(x4Mid, loopY, x2Mid, loopY, { color: PAL.red, pt: 1.4, dash: "dash" });
  addLineSeg(x2Mid, loopY, x2Mid, boxBottom + 0.03, {
    color: PAL.red,
    pt: 1.5,
    dash: "dash",
    endArrow: "triangle",
  });

  const loopLabelW = 5.40;
  const loopLabelX = (x2Mid + x4Mid) / 2 - loopLabelW / 2;
  s.addShape(SH.ROUNDED_RECTANGLE, {
    x: loopLabelX,
    y: loopY - 0.20,
    w: loopLabelW,
    h: 0.40,
    rectRadius: 0.06,
    fill: { color: PAL.bg },
    line: { color: PAL.red, pt: 0.9, dashType: "dash" },
  });
  s.addText("不通过打回返工 · 默认 2 轮不过自动止损交人拍板", {
    x: loopLabelX + 0.08,
    y: loopY - 0.19,
    w: loopLabelW - 0.16,
    h: 0.38,
    fontFace: FONT_ZH,
    fontSize: 11.5,
    bold: true,
    color: PAL.red,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
}

// ============================================================================
// P9 · Highlight 3B · VisionQA 纯视觉黑盒验收 — Left Hero Composite (~59.5%) | Right 3 Plain Anchors (~37%)
// ============================================================================
{
  const s = newSlide(9);
  addHeader(
    s,
    9,
    "08 · HIGHLIGHT 3B · VISIONQA BLACK-BOX VERIFICATION",
    "VisionQA 纯视觉黑盒验收：单测全绿不等于界面好用，替人扫清页面点测"
  );

  const leftW = 7.12; // ~59.5% of CW (11.973)
  const gap = 0.44;
  const rightX = MX + leftW + gap; // 8.24
  const rightW = CW - leftW - gap; // 4.413 (~36.9%)

  // Left Single Focal Visual: 1440x900 native composite with 2.5x crosshair + 100px pixel ruler magnifier
  const media = addCleanMedia(s, "visionqa-crosshair-focus.png", MX, 1.56, leftW, 5.06, {
    hAlign: "left",
    caption: "真实黑盒录屏 · 100px 像素标尺与点击准星 click(106, 121)",
    captionBold: true,
    captionColor: PAL.text,
    captionSize: 13.2,
    captionAlign: "left",
    pad: 0.04,
  });

  // Right 3 Minimal Human-Language Anchors (top & bottom aligned with left image, Argus Green primary accent)
  const topY = media.iy; // ~1.72
  const barH = 1.08;

  // 1. 纯像素黑盒操作
  addVLine(s, rightX, topY, barH, PAL.green, 0.055);
  s.addText("纯像素黑盒操作", {
    x: rightX + 0.18,
    y: topY - 0.02,
    w: rightW - 0.18,
    h: 0.38,
    fontFace: FONT_ZH,
    fontSize: 17.5,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("隔离浏览器不读 DOM，按像素标尺点测录屏\n像真人一样操作，专抓错位、遮挡与点不动", {
    x: rightX + 0.18,
    y: topY + 0.44,
    w: rightW - 0.18,
    h: 0.66,
    fontFace: FONT_ZH,
    fontSize: 13.6,
    color: PAL.muted,
    lineSpacingMultiple: 1.38,
    valign: "top",
    margin: 0,
    lang: "zh-CN",
  });

  // 2. 后台自动抓报错
  const y2 = topY + 1.66;
  addHLine(s, rightX, y2 - 0.29, rightW, PAL.hairline, 0.012);
  addVLine(s, rightX, y2, barH, PAL.green, 0.055);
  s.addText("后台自动抓报错", {
    x: rightX + 0.18,
    y: y2 - 0.02,
    w: rightW - 0.18,
    h: 0.38,
    fontFace: FONT_ZH,
    fontSize: 17.5,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("同步捕获控制台报错与接口 5xx\n缺截图实证自动降级未通过", {
    x: rightX + 0.18,
    y: y2 + 0.44,
    w: rightW - 0.18,
    h: 0.66,
    fontFace: FONT_ZH,
    fontSize: 13.8,
    color: PAL.muted,
    lineSpacingMultiple: 1.38,
    valign: "top",
    margin: 0,
    lang: "zh-CN",
  });

  // 3. 84 张 · 接入 Argus 实跑零异常 (aligned with P10 11/11 big-number visual weight)
  const y3 = topY + 3.32; // bottom y3 + barH = media.iy + media.ih (~6.12)
  addHLine(s, rightX, y3 - 0.29, rightW, PAL.hairline, 0.012);
  addVLine(s, rightX, y3, barH, PAL.green, 0.055);
  s.addText(
    [
      { text: "84", options: { fontFace: FONT_EN, fontSize: 24, bold: true, color: PAL.green } },
      { text: " 张", options: { fontFace: FONT_ZH, fontSize: 16, bold: true, color: PAL.green } },
      { text: " · 接入 Argus 实跑零异常", options: { fontFace: FONT_ZH, fontSize: 14.0, bold: true, color: PAL.text } },
    ],
    {
      x: rightX + 0.18,
      y: y3 - 0.04,
      w: rightW - 0.18,
      h: 0.44,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );
  s.addText("真实项目端到端巡检零报错\n自动带图回传 Zeus 交付卡", {
    x: rightX + 0.18,
    y: y3 + 0.46,
    w: rightW - 0.18,
    h: 0.64,
    fontFace: FONT_ZH,
    fontSize: 13.8,
    color: PAL.muted,
    lineSpacingMultiple: 1.38,
    valign: "top",
    margin: 0,
    lang: "zh-CN",
  });
}

// ============================================================================
// P10 · Highlight 3C · 实机验货证据包动图 + 防作弊实测 — Left Hard Proof | Right ~66% GIF Hero
// ============================================================================
{
  const s = newSlide(10);
  addHeader(
    s,
    10,
    "09 · HIGHLIGHT 3C · VERIFICATION EVIDENCE",
    "独立验货真证据：逐条挂实机截图，防偷改测试实测"
  );

  const leftW = 4.24;
  const gap = 0.32;
  const rightX = MX + leftW + gap;
  const rightW = CW - leftW - gap; // 7.413 (GIF full-height flush right, balanced whitespace!)

  // 1. 11 / 11 · 开工验货单逐条对齐 PASS
  addVLine(s, MX, 1.84, 1.00, PAL.green, 0.055);
  s.addText(
    [
      { text: "11 / 11", options: { fontFace: FONT_EN, fontSize: 23, bold: true, color: PAL.green } },
      { text: " · 开工验货单逐条对齐 PASS", options: { fontFace: FONT_ZH, fontSize: 13.0, bold: true, color: PAL.text } },
    ],
    {
      x: MX + 0.18,
      y: 1.82,
      w: leftW - 0.18,
      h: 0.46,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );
  s.addText("27 张真机截图 · 6 份脱敏日志\n0 红牌放行，2 条黄牌建议如实透出", {
    x: MX + 0.18,
    y: 2.34,
    w: leftW - 0.18,
    h: 0.56,
    fontFace: FONT_ZH,
    fontSize: 12.8,
    color: PAL.muted,
    lineSpacingMultiple: 1.36,
    valign: "top",
    margin: 0,
    lang: "zh-CN",
  });

  // 2. 正反对照 · 测试防作弊检查实测
  addHLine(s, MX, 3.24, leftW, PAL.hairline, 0.012);
  addVLine(s, MX, 3.56, 1.00, PAL.red, 0.055);
  s.addText(
    [
      { text: "正反对照", options: { fontFace: FONT_ZH, fontSize: 20, bold: true, color: PAL.red } },
      { text: " · 测试防作弊检查实测", options: { fontFace: FONT_ZH, fontSize: 13.5, bold: true, color: PAL.text } },
    ],
    {
      x: MX + 0.18,
      y: 3.54,
      w: leftW - 0.18,
      h: 0.46,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );
  s.addText(
    [
      { text: "合法补测正常放行\n", options: { fontFace: FONT_ZH, fontSize: 12.6, bold: true, color: PAL.green } },
      { text: "偷删用例或弱化断言红牌拦截", options: { fontFace: FONT_ZH, fontSize: 12.6, bold: true, color: PAL.red } },
    ],
    {
      x: MX + 0.18,
      y: 4.06,
      w: leftW - 0.18,
      h: 0.54,
      lineSpacingMultiple: 1.36,
      valign: "top",
      margin: 0,
      lang: "zh-CN",
    }
  );

  // 3. 上限止损 · 连续不过自动升级交人
  addHLine(s, MX, 4.96, leftW, PAL.hairline, 0.012);
  addVLine(s, MX, 5.28, 1.00, PAL.amberDeep, 0.055);
  s.addText(
    [
      { text: "上限止损", options: { fontFace: FONT_ZH, fontSize: 20, bold: true, color: PAL.amberDeep } },
      { text: " · 连续不过自动升级交人", options: { fontFace: FONT_ZH, fontSize: 13.5, bold: true, color: PAL.text } },
    ],
    {
      x: MX + 0.18,
      y: 5.26,
      w: leftW - 0.18,
      h: 0.46,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );
  s.addText("达轮次上限强制叫停转交 Zeus 裁决\n绝不死循环烧钱", {
    x: MX + 0.18,
    y: 5.78,
    w: leftW - 0.18,
    h: 0.56,
    fontFace: FONT_ZH,
    fontSize: 12.8,
    color: PAL.muted,
    lineSpacingMultiple: 1.36,
    valign: "top",
    margin: 0,
    lang: "zh-CN",
  });

  // Right Hero (~65%): Looping GIF (980x756, 6.9s exact), flush right to golden margin
  addCleanMedia(s, "loop-verify-evidence.gif", rightX, 1.42, rightW, 5.4, {
    isLoop: true,
    hAlign: "right",
    caption: "Argus 完整验货证据包 · 逐条清单与 27 张实机截图（6.9s）",
    captionColor: PAL.text,
    captionSize: 12,
    pad: 0.04,
  });
}

// ============================================================================
// P11 · Bonus 1 · Nyx 分层上下文系统 — Minimal Hairline Matrix LEFT | Live GIF RIGHT
// ============================================================================
{
  const s = newSlide(11);
  addHeader(
    s,
    11,
    "10 · BONUS 1 · SCOPED CONTEXT HIERARCHY",
    "Nyx（黑夜幕后之神）：用分层权限守护每层上下文"
  );

  const leftW = 6.32;
  const gap = 0.34;
  const rightX = MX + leftW + gap; // 7.34
  const rightW = CW - leftW - gap; // 5.313

  // Top anchor block (frameless, hairline-free breathing space)
  addHLine(s, MX, 1.54, 0.38, PAL.amber, 0.04);
  s.addText("双轨事实源 + 本地零依赖检索", {
    x: MX,
    y: 1.66,
    w: leftW,
    h: 0.34,
    fontFace: FONT_ZH,
    fontSize: 14.5,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText(
    "Markdown 提炼层（人类可读可改）+ SQLite 原始会话底账\n+ 本地可重建 FTS5（零外部向量库）",
    {
      x: MX,
      y: 2.02,
      w: leftW,
      h: 0.56,
      fontFace: FONT_ZH,
      fontSize: 11.8,
      color: PAL.muted,
      lineSpacingMultiple: 1.28,
      valign: "top",
      margin: 0,
      lang: "zh-CN",
    }
  );

  // Lower block: Minimal 5-row, 3-column hairline permission matrix
  const tblTitleY = 2.86;
  s.addText("Hierarchy 5 层权限矩阵", {
    x: MX,
    y: tblTitleY,
    w: leftW,
    h: 0.28,
    fontFace: FONT_ZH,
    fontSize: 12.2,
    bold: true,
    color: PAL.amberDeep,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });

  const c1W = 1.62;
  const c2W = 2.34;
  const c3W = leftW - c1W - c2W; // 2.36
  const c1X = MX;
  const c2X = MX + c1W;
  const c3X = MX + c1W + c2W;

  const hdrY = tblTitleY + 0.34;
  s.addText("层级", {
    x: c1X,
    y: hdrY,
    w: c1W - 0.08,
    h: 0.32,
    fontFace: FONT_ZH,
    fontSize: 11,
    bold: true,
    color: PAL.muted,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("看什么", {
    x: c2X,
    y: hdrY,
    w: c2W - 0.1,
    h: 0.32,
    fontFace: FONT_ZH,
    fontSize: 11,
    bold: true,
    color: PAL.muted,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("刻意隔离 / 写权", {
    x: c3X,
    y: hdrY,
    w: c3W,
    h: 0.32,
    fontFace: FONT_ZH,
    fontSize: 11,
    bold: true,
    color: PAL.muted,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  addHLine(s, MX, hdrY + 0.35, leftW, PAL.muted, 0.016);

  const matrixRows = [
    {
      tier: "L0 Zeus",
      tierCol: PAL.amberDeep,
      see: "全局画像 + 项目目录\n+ Lessons 索引",
      iso: "默认不灌细节 · 唯一写全局",
      isoCol: PAL.amberDeep,
    },
    {
      tier: "L1 Hermes",
      tierCol: PAL.text,
      see: "仅当前项目摘要\n+ 本项目 Lesson",
      iso: "物理隔断他项 · 严格只读",
      isoCol: PAL.muted,
    },
    {
      tier: "对齐层 · Council",
      tierCol: PAL.text,
      see: "产品品味 + 用户裁决偏好",
      iso: "屏蔽底层代码细节 · 只谈产品规则",
      isoCol: PAL.muted,
    },
    {
      tier: "L2 Hephaestus",
      tierCol: PAL.text,
      see: "当前工单 + 精准直注\n≤2 条编码坑",
      iso: "屏蔽全局与跨项目噪音 · 无写权",
      isoCol: PAL.muted,
    },
    {
      tier: "L2 Argus",
      tierCol: PAL.green,
      see: "仅冻结考卷 + 只读沙盒",
      iso: "清零历史盲审 · 只沉淀真实教训",
      isoCol: PAL.green,
    },
  ];

  const rowH = 0.56;
  const rowStartY = hdrY + 0.38;
  matrixRows.forEach((r, i) => {
    const ry = rowStartY + i * rowH;
    s.addText(r.tier, {
      x: c1X,
      y: ry,
      w: c1W - 0.08,
      h: rowH,
      fontFace: FONT_ZH,
      fontSize: 10.8,
      bold: true,
      color: r.tierCol,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(r.see, {
      x: c2X,
      y: ry,
      w: c2W - 0.1,
      h: rowH,
      fontFace: FONT_ZH,
      fontSize: 10.4,
      color: PAL.text,
      lineSpacingMultiple: 1.18,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    s.addText(r.iso, {
      x: c3X,
      y: ry,
      w: c3W,
      h: rowH,
      fontFace: FONT_ZH,
      fontSize: 10.4,
      color: r.isoCol,
      lineSpacingMultiple: 1.18,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    });
    addHLine(s, MX, ry + rowH, leftW, PAL.hairline, 0.011);
  });

  // Subtle bottom proof footnote (zero box/pill)
  addVLine(s, MX, 6.46, 0.24, PAL.green, 0.04);
  s.addText(
    [
      {
        text: "BlackNote 跨轮复用历史踩坑教训前后实测：验收 ",
        options: { fontFace: FONT_ZH, fontSize: 11.0, color: PAL.muted },
      },
      {
        text: "13/13 一次过",
        options: { fontFace: FONT_ZH, fontSize: 11.0, bold: true, color: PAL.green },
      },
      {
        text: "，耗时 ",
        options: { fontFace: FONT_ZH, fontSize: 11.0, color: PAL.muted },
      },
      {
        text: "-35%",
        options: { fontFace: FONT_EN, fontSize: 11.0, bold: true, color: PAL.amberDeep },
      },
    ],
    {
      x: MX + 0.14,
      y: 6.4,
      w: leftW - 0.14,
      h: 0.36,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );

  // Right Hero: Looping GIF (980x624, exact aspect preserved, vertically centered)
  addCleanMedia(s, "loop-nyx-evolve.gif", rightX, 1.98, rightW, 4.24, {
    isLoop: true,
    hAlign: "right",
    caption: "Nyx 上下文面板 · 本地演进实机录屏（7.0s）",
    captionColor: PAL.text,
    captionSize: 11.8,
    pad: 0.04,
  });
}

// ============================================================================
// P12 · Bonus 2 · 工程反思 — Clean Two-Column Typographic Contrast
// ============================================================================
{
  const s = newSlide(12);
  addHeader(
    s,
    12,
    "11 · BONUS 2 · ENGINEERING REFLECTION",
    "最难的克制：为了更稳，我们亲手删掉了什么"
  );

  const midX = MX + CW / 2;
  const colGap = 0.46;
  const colW = CW / 2 - colGap;

  // Left Column: 0 行
  addHLine(s, MX, 1.88, 0.46, PAL.amber, 0.048);
  s.addText(
    [
      { text: "0", options: { fontFace: FONT_EN, fontSize: 60, bold: true, color: PAL.amberDeep } },
      { text: " 行", options: { fontFace: FONT_ZH, fontSize: 48, bold: true, color: PAL.amberDeep } },
    ],
    {
      x: MX,
      y: 2.12,
      w: colW,
      h: 1.04,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );
  s.addText("内置 Coding Agent 循环", {
    x: MX,
    y: 3.16,
    w: colW,
    h: 0.42,
    fontFace: FONT_ZH,
    fontSize: 18,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  addHLine(s, MX, 3.74, colW, PAL.hairline, 0.014);
  s.addText("第一性原理定边界", {
    x: MX,
    y: 3.96,
    w: colW,
    h: 0.38,
    fontFace: FONT_ZH,
    fontSize: 15.5,
    bold: true,
    color: PAL.amberDeep,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText(
    "目标不是再造 Coding Agent（直接接入 Pi Agent / OpenCode），而是造 Attention Relief × Build Trust 系统。\n架构单测机械锁死 0 行内置编码循环。",
    {
      x: MX,
      y: 4.44,
      w: colW,
      h: 1.38,
      fontFace: FONT_ZH,
      fontSize: 13.8,
      color: PAL.muted,
      lineSpacingMultiple: 1.48,
      valign: "top",
      margin: 0,
      lang: "zh-CN",
    }
  );

  // Subtle center vertical hairline
  addVLine(s, midX, 1.9, 4.18, PAL.hairline, 0.014);

  // Right Column: -9,269 行
  const rx = midX + colGap;
  addHLine(s, rx, 1.88, 0.46, PAL.green, 0.048);
  s.addText(
    [
      { text: "-9,269", options: { fontFace: FONT_EN, fontSize: 58, bold: true, color: PAL.green } },
      { text: " 行", options: { fontFace: FONT_ZH, fontSize: 48, bold: true, color: PAL.green } },
    ],
    {
      x: rx,
      y: 2.12,
      w: colW,
      h: 1.04,
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );
  s.addText("净删静态 YAML 流水线", {
    x: rx,
    y: 3.16,
    w: colW,
    h: 0.42,
    fontFace: FONT_ZH,
    fontSize: 18,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  addHLine(s, rx, 3.74, colW, PAL.hairline, 0.014);
  s.addText("踩出来的独立判断力（Rail → Fence）", {
    x: rx,
    y: 3.96,
    w: colW,
    h: 0.38,
    fontFace: FONT_ZH,
    fontSize: 15.5,
    bold: true,
    color: PAL.green,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText(
    "AI 提的每条方案单看都无比正确，叠在一起却是僵硬铁轨；\n亲手踩坑挥刀删轨：拆铁轨（Rail）、留物理围栏（Fence），\n把自由度还给强模型。",
    {
      x: rx,
      y: 4.44,
      w: colW,
      h: 1.38,
      fontFace: FONT_ZH,
      fontSize: 13.8,
      color: PAL.muted,
      lineSpacingMultiple: 1.48,
      valign: "top",
      margin: 0,
      lang: "zh-CN",
    }
  );
}

// ============================================================================
// P13 · Bonus 3 · 活体实战靶场 BlackNote — Visual LEFT + Latest Proof Numbers RIGHT
// ============================================================================
{
  const s = newSlide(13);
  addHeader(
    s,
    13,
    "12 · BONUS 3 · LIVING DOGFOOD BENCHMARK",
    "BlackNote：以真产品作活体靶场，拉高产量与稳健度"
  );

  const leftW = 6.32;
  const gap = 0.48;
  const rightX = MX + leftW + gap;
  const rightW = CW - leftW - gap; // 5.173

  addCleanMedia(s, "blacknote-live-v07.png", MX, 1.44, leftW, 5.36, {
    hAlign: "left",
    caption: "线上实拍：极简黑白 CS·AI 社区 · 65 篇笔记 · 39 张黑白技术图 · 0 报错",
    captionSize: 12.2,
    captionBold: true,
    captionColor: PAL.text,
    captionAlign: "left",
    pad: 0.04,
  });

  // Right bare editorial proof column (ZERO cards!)
  s.addText("Living Dogfooding", {
    x: rightX,
    y: 1.44,
    w: rightW,
    h: 0.3,
    fontFace: FONT_EN,
    fontSize: 14,
    bold: true,
    color: PAL.amber,
    valign: "middle",
    margin: 0,
  });
  s.addText(
    "每加一项新能力，直接拿零第三方依赖的 BlackNote 真刀真枪迭代一个特性，同步暴露缺陷、沉淀真实交付。",
    {
      x: rightX,
      y: 1.76,
      w: rightW,
      h: 0.58,
      fontFace: FONT_ZH,
      fontSize: 13.0,
      color: PAL.muted,
      lineSpacingMultiple: 1.3,
      valign: "top",
      margin: 0,
      lang: "zh-CN",
    }
  );

  const proofNums = [
    {
      val: "65 篇",
      lbl: " · 全功能社区",
      sub: "FLIP 动效、三流推荐、Thread/Quote、SSE 私信与 FTS5，\n支持投票 Poll、Community Notes 及本地 LaTeX/Mermaid",
      col: PAL.amberDeep,
    },
    {
      val: "288 / 288",
      lbl: "  自动化测试全绿",
      sub: "全程由 Olympus4SWE 驱动演进，公开仓走并发 PR + GitHub Actions CI 自动解冲突返修",
      col: PAL.green,
    },
    {
      val: "772 RPS",
      lbl: " · P95 < 5 ms",
      sub: "零第三方依赖单体架构，多轮 Argus VisionQA 独立验货零报错",
      col: PAL.amberDeep,
    },
  ];

  proofNums.forEach((p, i) => {
    const py = 2.46 + i * 1.48;
    addHLine(s, rightX, py, rightW, PAL.hairline, 0.014);
    s.addText(
      [
        {
          text: p.val,
          options: {
            fontFace: /[\u4e00-\u9fff]/.test(p.val) ? FONT_ZH : FONT_EN,
            fontSize: 30,
            bold: true,
            color: p.col,
          },
        },
        {
          text: p.lbl,
          options: {
            fontFace: FONT_ZH,
            fontSize: 15.8,
            bold: true,
            color: PAL.text,
          },
        },
      ],
      {
        x: rightX,
        y: py + 0.14,
        w: rightW,
        h: 0.52,
        valign: "middle",
        margin: 0,
        lang: "zh-CN",
      }
    );
    s.addText(p.sub, {
      x: rightX,
      y: py + 0.72,
      w: rightW,
      h: 0.62,
      fontFace: FONT_ZH,
      fontSize: 13.0,
      color: PAL.muted,
      lineSpacingMultiple: 1.32,
      valign: "top",
      margin: 0,
      lang: "zh-CN",
    });
  });
}

// ============================================================================
// P14 · 总结与 Q&A — Dual-Pillar Mirror + Full Closed-Loop Strip + Quiet Closing
// ============================================================================
{
  const s = newSlide(14);
  addHeader(s, 14, "13 · SUMMARY & Q&A", "总结：Relieve Attention  ×  Build Trust");

  // Top-Middle: Dual-Pillar Left/Right Open Columns (ZERO heavy cards, hairline + whitespace)
  const midX = MX + CW / 2;
  const colW = CW / 2 - 0.38;

  // Left Pillar (Amber)
  addHLine(s, MX, 1.72, 0.44, PAL.amber, 0.048);
  s.addText("支柱 1 · 架构与前端降噪", {
    x: MX,
    y: 1.9,
    w: colW,
    h: 0.48,
    fontFace: FONT_ZH,
    fontSize: 22,
    bold: true,
    color: PAL.amberDeep,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("Zeus 唯一入口 · Hermes 分车道 · L0 极简专注，\n把海量细节压在底层", {
    x: MX,
    y: 2.48,
    w: colW,
    h: 0.88,
    fontFace: FONT_ZH,
    fontSize: 16,
    color: PAL.text,
    lineSpacingMultiple: 1.4,
    valign: "top",
    margin: 0,
    lang: "zh-CN",
  });

  // Center Vertical Hairline
  addVLine(s, midX, 1.74, 1.62, PAL.hairline, 0.014);

  // Right Pillar (Argus Green)
  const rightColX = midX + 0.38;
  addHLine(s, rightColX, 1.72, 0.44, PAL.green, 0.048);
  s.addText("支柱 2 · 工程级 Build Trust", {
    x: rightColX,
    y: 1.9,
    w: colW,
    h: 0.48,
    fontFace: FONT_ZH,
    fontSize: 22,
    bold: true,
    color: PAL.green,
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText("Council 先对齐 · worktree 围栏\nArgus 冷启动独立验货 · Nyx 跨轮避坑", {
    x: rightColX,
    y: 2.48,
    w: colW,
    h: 0.88,
    fontFace: FONT_ZH,
    fontSize: 16,
    color: PAL.text,
    lineSpacingMultiple: 1.4,
    valign: "top",
    margin: 0,
    lang: "zh-CN",
  });

  // Middle Soft Strip: Full Closed-Loop Landed
  s.addShape(SH.RECTANGLE, {
    x: MX,
    y: 3.72,
    w: CW,
    h: 0.66,
    fill: { color: PAL.surface },
    line: { type: "none" },
  });
  addVLine(s, MX, 3.72, 0.66, PAL.green, 0.055);
  s.addText(
    [
      {
        text: "已落地闭环",
        options: { fontFace: FONT_ZH, fontSize: 14.5, bold: true, color: PAL.green },
      },
      {
        text: "    |    ",
        options: { fontFace: FONT_EN, fontSize: 14.5, color: PAL.faint },
      },
      {
        text: "Council 对齐  →  Hermes 自由编排  →  Argus 零信任 + VisionQA 验货  →  Nyx 分层上下文",
        options: { fontFace: FONT_ZH, fontSize: 14.5, color: PAL.text },
      },
    ],
    {
      x: MX + 0.24,
      y: 3.72,
      w: CW - 0.36,
      h: 0.66,
      align: "center",
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );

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
    y: 4.66,
    w: qMark,
    h: qMark,
  });
  s.addText("Thank You & Q&A", {
    x: qStartX + qMark + 0.24,
    y: 4.64,
    w: qTextW,
    h: 0.72,
    fontFace: FONT_EN,
    fontSize: 34,
    bold: true,
    color: PAL.text,
    valign: "middle",
    margin: 0,
  });
  s.addText("欢迎各位老师批评指正、随时提问  ·  同包配套：源码 / 演示视频 / 工程笔记", {
    x: MX,
    y: 5.44,
    w: CW,
    h: 0.36,
    fontFace: FONT_ZH,
    fontSize: 14.5,
    color: PAL.muted,
    align: "center",
    valign: "middle",
    margin: 0,
    lang: "zh-CN",
  });
  s.addText(
    [
      {
        text: "GitHub 仓库：",
        options: { fontFace: FONT_ZH, fontSize: 13.8, bold: true, color: PAL.text },
      },
      {
        text: "https://github.com/kyrie21z/Olympus4SWE",
        options: {
          fontFace: FONT_EN,
          fontSize: 13.8,
          bold: true,
          color: PAL.amberDeep,
          underline: true,
          hyperlink: {
            url: "https://github.com/kyrie21z/Olympus4SWE",
            tooltip: "打开 Olympus4SWE GitHub 仓库",
          },
        },
      },
    ],
    {
      x: MX,
      y: 5.88,
      w: CW,
      h: 0.36,
      align: "center",
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );
  s.addText(
    [
      {
        text: "案例项目 BlackNote：",
        options: { fontFace: FONT_ZH, fontSize: 13.8, bold: true, color: PAL.text },
      },
      {
        text: "https://github.com/kyrie21z/blacknote",
        options: {
          fontFace: FONT_EN,
          fontSize: 13.8,
          bold: true,
          color: PAL.amberDeep,
          underline: true,
          hyperlink: {
            url: "https://github.com/kyrie21z/blacknote",
            tooltip: "打开 BlackNote 案例项目 GitHub 仓库",
          },
        },
      },
    ],
    {
      x: MX,
      y: 6.26,
      w: CW,
      h: 0.36,
      align: "center",
      valign: "middle",
      margin: 0,
      lang: "zh-CN",
    }
  );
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

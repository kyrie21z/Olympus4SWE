import type { GoalSpec } from "../api/types";

export type TemplateKind = "search" | "save" | "detail" | "visible";
export type TemplateFields = {
  input: string;
  value: string;
  button: string;
  result: string;
  expected: string;
};

type Extra = "retry" | "concurrency" | "dual";
type Recommendation = {
  primary: TemplateKind;
  related: TemplateKind[];
  evidence: string[];
  extras: Extra[];
};

// Order is the priority for projects with several applicable flows.
const rules: [TemplateKind, RegExp][] = [
  ["save", /(?<![已未])(?:保存|提交|发布(?!时间|日期|者)|新增|新建|创建|写入)|\b(?:saves?|saving|submits?|submitting|publish(?:es|ing)?|creates?|creating)\b/i],
  ["search", /搜索|检索|查询|筛选|过滤|\b(?:search|filter)(?:es|s|ing)?\b|\bquer(?:y|ies)\b/i],
  ["detail", /详情|详细信息|查看全文|\bdetails?\b/i],
];
const negativeZh = /无需|无须|禁止|排除|没有|范围外|[不未](?:支持|包含|提供|实现|涉及|允许|开放|要求)|不(?:含|需|做|在|可|能|得|要|保存|提交|发布|搜索|筛选|展示)/;
const negativeEn = /\b(?:no|not|never|without|cannot|exclude[sd]?|unsupported|out of scope)\b|n['’]t\b/i;
const boundary = /[。；;！!？?\n.]|但|\bbut\b|[，,]\s*(?=支持|允许|不|无需|禁止|no\b|(?:do|must|should) not\b)/i;

export function recommendTemplates(spec: GoalSpec): Recommendation | null {
  if (spec.deliverable_kind !== "web_app") return null;
  // Only requirement text can explain a match. Ignore goals, assumptions and exclusions.
  const requirements = (spec.requirements ?? []).map((req) => {
    const criteria = req.ears_criteria?.length
      ? req.ears_criteria.map((item) => [item.condition, item.outcome].join(" "))
      : req.acceptance_criteria ?? [];
    const text = [req.description, ...criteria]
      .flatMap((line) => line.split(boundary))
      .filter((part) => !negativeZh.test(part) && !negativeEn.test(part))
      .join(" ");
    return { id: req.id, text };
  });
  const matches = rules.map(([kind, pattern]) => ({
    kind,
    ids: requirements.filter((r) => pattern.test(r.text)).map((r) => r.id),
  })).filter((match) => match.ids.length);
  const [first, ...rest] = matches;
  const text = requirements.map((r) => r.text).join("\n");
  const extras: Extra[] = [];
  if (first?.kind === "save" || /重试|幂等|重复写入|\b(?:retr(?:y|ies)|idempoten\w*)\b/i.test(text)) {
    extras.push("retry");
  }
  if (/编辑|续编|标签页|并发|版本冲突|\b(?:edit(?:s|ing)?|concurren(?:t|cy)|(?:multi|cross)[- ]tab|(?:two|multiple) tabs|version conflict)\b/i.test(text)) {
    extras.push("concurrency");
  }
  const desktop = /桌面|电脑端|PC端|\bdesktop\b/i.test(text);
  const mobile = /手机|移动端|\b(?:mobile|phone)\b/i.test(text);
  if ((desktop && mobile) || /双端|响应式|\bresponsive\b/i.test(text)) extras.push("dual");
  return {
    primary: first?.kind ?? "visible",
    related: rest.map((match) => match.kind),
    evidence: [...new Set(first?.ids)],
    extras,
  };
}

type Action =
  | { op: "fill"; selector: string; value: string }
  | { op: "click" | "visible"; selector: string }
  | { op: "reload" };

function validText(text: string, limit: number) {
  return text.trim().length > 0 && [...text].length <= limit && !/[\0\p{Surrogate}]/u.test(text);
}

// Leave full CSS parsing to the editor. Reject malformed or chained locator expressions here.
function validSelector(text: string) {
  if (!validText(text, 300)) return false;
  const css = text.trim().replace(/\\.|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'/g, "x");
  if (/>>|[{}'"\r\n]|^[>+~,/]|[.#,>+~:]$|^\w+\s*=|:\/\//.test(css)) return false;
  const closing: string[] = [];
  for (const c of css) {
    if (c === "(" || c === "[") closing.push(c === "(" ? ")" : "]");
    if ((c === ")" || c === "]") && c !== closing.pop()) return false;
  }
  return closing.length === 0;
}

export function buildBrowserSuite(
  spec: GoalSpec, approved: boolean, kind: TemplateKind, fields: TemplateFields,
) {
  if (spec.deliverable_kind !== "web_app" || !approved || !/^sha256:[a-f0-9]{64}$/.test(spec.content_hash)) return null;
  if (!validText(fields.expected, 160) || !validSelector(fields.result)) return null;
  const actions: Action[] = [];
  if (kind === "search" || kind === "save") {
    if (!validSelector(fields.input) || !validText(fields.value, 1000)) return null;
    actions.push({ op: "fill", selector: fields.input.trim(), value: fields.value });
  }
  if (kind !== "visible") {
    if (!validSelector(fields.button)) return null;
    actions.push({ op: "click", selector: fields.button.trim() });
  }
  const check = { op: "visible" as const, selector: fields.result.trim() };
  actions.push(check);
  if (kind === "save") actions.push({ op: "reload" }, check);
  return {
    spec_hash: spec.content_hash,
    before_restart: [{ expected: fields.expected.trim(), actions }],
  };
}

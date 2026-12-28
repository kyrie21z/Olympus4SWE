import { Download, MonitorCheck } from "lucide-react";
import { useState } from "react";

import type { GoalSpec } from "../api/types";
import { useT } from "../i18n";
import {
  buildBrowserSuite, recommendTemplates, type TemplateFields, type TemplateKind,
} from "../lib/browserTemplates";
import "../styles/browser-templates.css";

const labels: Record<TemplateKind, string> = {
  save: "保存后刷新", search: "搜索结果", detail: "列表到详情", visible: "页面内容",
};
const flow: Record<TemplateKind, string> = {
  save: "输入 → 保存 → 检查结果 → 刷新后再检查",
  search: "输入 → 查询 → 检查匹配项",
  detail: "打开条目 → 检查详情",
  visible: "打开首页 → 检查内容",
};
const reasons: Record<TemplateKind, string> = {
  save: "需求包含数据写入，建议保存后刷新页面，核对内容是否保留。",
  search: "需求包含查询操作，建议提交关键词后检查指定结果。",
  detail: "需求包含内容浏览，建议打开列表中的一项并核对详情。",
  visible: "先检查关键内容能否显示，也可选择更具体的业务操作。",
};
const extras = {
  retry: ["重试幂等", "browser-idempotency"],
  concurrency: ["多标签页并发", "browser-concurrency"],
  dual: ["桌面与手机", "dual-device"],
};
const blank: TemplateFields = { input: "", value: "", button: "", result: "", expected: "" };

function validSelector(value: string) {
  return !value || CSS.supports("selector(" + value + ")");
}

function download(suite: NonNullable<ReturnType<typeof buildBrowserSuite>>, kind: TemplateKind) {
  const file = new Blob([JSON.stringify(suite, null, 2) + "\n"], { type: "application/json" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(file);
  link.download = `browser-${kind}.json`;
  document.body.append(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

export function BrowserTemplates({ spec, approved }: { spec: GoalSpec; approved: boolean }) {
  const t = useT();
  const advice = recommendTemplates(spec);
  const [kind, setKind] = useState<TemplateKind>(advice?.primary ?? "visible");
  const [fields, setFields] = useState(blank);
  const [confirmed, setConfirmed] = useState(false);
  if (!advice) return (
    <details className="browser-templates">
      <summary>{t("浏览器测试模板")}</summary>
      <p>{t("独立浏览器套件仅支持交付形态为 web_app 的项目。")}</p>
    </details>
  );
  const primary = advice.primary;
  const editable = approved && /^sha256:[a-f0-9]{64}$/.test(spec.content_hash ?? "");
  const suite = buildBrowserSuite(spec, approved, kind, fields);
  const selectorsValid = [fields.input, fields.button, fields.result].every(validSelector);
  const canDownload = editable && suite && selectorsValid && confirmed;
  const examples = {
    save: ["#title", "#save", "[data-testid=saved-title]"],
    search: ["#query", "#search", "[data-testid=matching-note]"],
    detail: ["", ".list-item a", ".detail h1"],
    visible: ["", "", "main h1"],
  }[kind];

  function field(name: keyof TemplateFields, label: string, placeholder: string) {
    const css = name !== "value" && name !== "expected";
    const invalid = css && !validSelector(fields[name]);
    return (
      <label>
        {t(label)}
        <input className="field" name={name} value={fields[name]} type="text" autoComplete="off" required
          placeholder={placeholder} maxLength={css ? 300 : name === "expected" ? 160 : 1000}
          aria-invalid={invalid}
          onChange={e => { setFields({ ...fields, [name]: e.target.value }); setConfirmed(false); }} />
        {invalid && <span role="alert">{t("请使用有效的 CSS 选择器。")}</span>}
      </label>
    );
  }

  return (
    <details className="browser-templates">
      <summary>
        <MonitorCheck size={16} aria-hidden="true" />
        {t("浏览器测试模板")}
        <span>{t("推荐 · {name}", { name: t(labels[primary]) })}</span>
      </summary>
      <div className="browser-template-body">
        <p>{t(reasons[primary])}{" "}
          {advice.evidence.length > 0 && <code>{advice.evidence.join(" · ")}</code>}
        </p>
        <label>
          {t("测试场景")} <span className="card-note">{t(flow[kind])}</span>
          <select className="field" data-template-kind="" value={kind} onChange={e => {
            setKind(e.target.value as TemplateKind);
            setFields(blank);
            setConfirmed(false);
          }}>
            {[...new Set([primary, ...advice.related, ...Object.keys(labels) as TemplateKind[]])].map(key =>
              <option key={key} value={key}>{t(labels[key])}</option>)}
          </select>
        </label>
        {editable ? <>
          <div className="browser-template-fields">
            {examples[0] && field("input", "输入框选择器", examples[0])}
            {examples[0] && field("value", "测试输入", t("仅使用测试数据"))}
            {examples[1] && field("button", "点击目标选择器", examples[1])}
            {field("result", "结果选择器", examples[2])}
            {field("expected", "预期结果说明", t("描述需要核对的业务结果"))}
          </div>
          <p className="card-note">
            {t("自动断言检查结果元素是否可见。请用能唯一标识预期结果的选择器，说明文字仅用于报告。")}
          </p>
          <div className="browser-template-actions">
            <label>
              <input type="checkbox" checked={confirmed} disabled={!suite || !selectorsValid}
                onChange={e => setConfirmed(e.target.checked)} />
              {t("我已核对选择器、测试数据和需求版本 v{version}", { version: spec.version })}
            </label>
            <button data-download-suite="" type="button" className="btn btn-primary" disabled={!canDownload}
              onClick={() => { if (canDownload && suite) download(suite, kind); }}>
              <Download size={15} aria-hidden="true" /> {t("下载测试套件")}
            </button>
          </div>
          <p className="card-note">
            {t("将 JSON 保存在被测工作区外，启动执行进程前将 OLYMPUS_BROWSER_SUITE 指向该文件。下载不会启动测试。")}
          </p>
        </> : <p>{t("需求批准且版本摘要有效后可配置并下载。")}</p>}
        {advice.extras.length > 0 && <div className="browser-template-more">
          <strong>{t("建议另行复验")}</strong>
          {advice.extras.map(key => <a key={key} target="_blank" rel="noopener noreferrer"
            href={`https://github.com/kyrie21z/Olympus4SWE/blob/main/docs/examples/${extras[key][1]}.md`}>
            {t(extras[key][0])} ↗
          </a>)}
        </div>}
      </div>
    </details>
  );
}

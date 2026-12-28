import { useState } from "react";
import type { ProductVerificationView } from "../api/types";
import { tr, useT } from "../i18n";
import { Badge } from "./ui";

type Verification = ProductVerificationView;
type Check = NonNullable<Verification["checks"]>[number];

// Check identifiers carry the context. Keep original diagnostics in the inspector.
export function describeProblems(verification: Verification) {
  const checks = verification.checks ?? [];
  const messages = new Map<string, string>();
  const step = checks.find(c => c.name.startsWith("browser_step_") && c.status === "failed");
  for (const check of checks) {
    if (check.status !== "failed" && check.status !== "unverified") continue;
    const [kind, value, ...reference] = check.name.split(":");
    if (kind === "browser_suite" && step && check.status === "failed") {
      messages.set(check.detail ?? "", tr("第 {n} 步未达到预期 · {expected}", {
        n: step.name.slice("browser_step_".length), expected: step.detail ?? "",
      }));
    } else if (kind === "delivery_log" && value && reference.length) {
      messages.set(check.detail ?? "", tr("第 {n} 份日志缺失或与记录不符 · {ref}", {
        n: value, ref: reference.join(":"),
      }));
    } else if (kind === "artifact_integrity" && value) {
      messages.set(check.detail ?? "", tr("证据文件缺失或已更改 · {files}", {
        files: value.split(",").join(", "),
      }));
    }
  }
  const other = (verification.failures ?? []).filter(text => !messages.has(text));
  return [...messages.values(), ...other.map(legacyProblem)];
}

// Archived runs predating delivery_log identifiers only have the old English text.
function legacyProblem(text: string) {
  const log = text.match(/^Delivery check (\d+) \(([^)]+)\): missing or inconsistent log$/);
  return log ? tr("第 {n} 份日志缺失或与记录不符 · {ref}", { n: log[1], ref: log[2] }) : tr(text);
}

export function VerificationBadge({ verification }: { verification: Verification }) {
  const t = useT();
  const incomplete = verification.checks?.some((c) => c.status === "unverified");
  const failure = verification.checks?.some((c) => c.status === "failed");
  if (incomplete && !failure) return <Badge variant="warn">{t("证据不足，暂缓交付")}</Badge>;
  return (
    <Badge variant={verification.passed ? "ok" : "bad"}>
      {verification.passed ? t("✓ 实机通过") : t("✕ 实机未通过")}
    </Badge>
  );
}

export function isBusinessCheck(check: Check) {
  return check.name.startsWith("browser_step_") || check.name.startsWith("delivery_log:") ||
    check.name.startsWith("artifact_integrity:") ||
    ["browser_suite", "delivery_evidence", "artifact_integrity"].includes(check.name);
}

function Result({ status }: { status: string }) {
  const t = useT();
  switch (status) {
    case "passed": return <Badge variant="ok">{t("通过")}</Badge>;
    case "failed": return <Badge variant="bad">{t("失败")}</Badge>;
    case "skipped": return <Badge variant="muted">{t("未执行")}</Badge>;
    default: return <Badge variant="warn">{t("未验证")}</Badge>;
  }
}

export function BrowserEvidence({ verification, shotUrl, openTemplates }: {
  verification: Verification;
  shotUrl: string | null;
  openTemplates?: () => void;
}) {
  const t = useT();
  const checks = verification.checks ?? [];
  const suite = checks.find((c) => c.name === "browser_suite");
  const steps = checks.filter((c) => c.name.startsWith("browser_step_"));
  const gaps = checks.filter((c) => c.status === "unverified");
  const passed = steps.filter((c) => c.status === "passed").length;
  const failed = steps.findIndex((c) => c.status === "failed");
  const terminal = failed >= 0 ? failed : steps.findLastIndex((c) => c.status !== "skipped");
  const [picked, setPicked] = useState<number>();
  const index = picked ?? Math.max(terminal, 0);
  const current = steps[index];
  const proof = checks.find((c) => c.name === "delivery_evidence");
  if (!suite && !gaps.length && !proof) return null;
  const title = suite ? t("独立浏览器业务测试") : t("验收证据核对");
  return (
    <section className="browser-proof" aria-label={title}>
      <div className="view-head-meta">
        <strong>{title}</strong>
        {suite ? <Result status={suite.status} /> : null}
        {steps.length ? (
          <span className="card-note">
            {t("{passed} / {total} 步通过", { passed, total: steps.length })}
            {" · "}{t("{count} 步未执行", { count: steps.filter((c) => c.status === "skipped").length })}
          </span>
        ) : null}
        {proof || gaps.length ? (
          <Badge variant={gaps.length ? "warn" : "ok"}>
            {gaps.length ? t("验收证据待核实") : t("交付日志核对通过")}
          </Badge>
        ) : null}
      </div>

      {suite?.status === "skipped" && !steps.length ? (
        <p className="card-note">{t("未配置业务用例，首页探测不计作业务测试。")}
          {openTemplates && <button type="button" className="btn btn-quiet" onClick={openTemplates}>
            {t("查看推荐模板")}
          </button>}
        </p>
      ) : null}
      {current ? (
        <div className="browser-proof-grid">
          <ol>
            {steps.map((c, i) => (
              <li key={c.name}>
                <button type="button" aria-pressed={index === i} onClick={() => setPicked(i)}>
                  <span>{String(i + 1).padStart(2, "0")}</span>
                  <span>{c.detail}</span>
                  <Result status={c.status} />
                </button>
              </li>
            ))}
          </ol>
          <div className="browser-proof-detail" aria-live="polite">
            <div className="view-head-meta">
              <strong>{t("步骤 {n}", { n: index + 1 })}</strong>
              <Result status={current.status} />
            </div>
            <p>{t("预期结果")} · {current.detail}</p>
            <p className="card-note">
              {current.status === "failed" ? t("页面未达到预期，修复后需从头复测。") :
                current.status === "skipped" ? t("前序检查中断，此步骤未执行。") :
                current.status === "passed" ? t("浏览器已确认页面符合预期。") :
                t("本次未取得可核验的浏览器结果。")}
            </p>
            {index === terminal && shotUrl ? (
              <a href={shotUrl} target="_blank" rel="noopener">
                <img src={shotUrl} alt={t("浏览器现场截图")} />
                {failed >= 0 ? t("查看失败现场") : t("查看最后一步截图")} ↗
              </a>
            ) : terminal >= 0 && index !== terminal ? (
              <button type="button" className="btn btn-quiet" onClick={() => setPicked(terminal)}>
                {t("返回最后执行的步骤")}
              </button>
            ) : null}
          </div>
        </div>
      ) : null}
    </section>
  );
}

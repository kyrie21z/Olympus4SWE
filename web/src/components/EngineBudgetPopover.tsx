import { useEffect, useRef, useState } from "react";

import { getZeusEngineStatus, type ZeusEngineStatusResponse } from "../api/zeusClient";
import { useT } from "../i18n";

function formatUsd(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return "$0.00";
  if (value < 0.01) return `$${value.toFixed(4)}`;
  return `$${value.toFixed(2)}`;
}

function formatTokens(count: number): string {
  if (!Number.isFinite(count) || count <= 0) return "0";
  if (count >= 1_000_000) return `${(count / 1_000_000).toFixed(1)}M`;
  if (count >= 1_000) return `${(count / 1_000).toFixed(1)}k`;
  return String(count);
}

export function EngineBudgetPopover() {
  const t = useT();
  const [open, setOpen] = useState(false);
  const [status, setStatus] = useState<ZeusEngineStatusResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const wrapRef = useRef<HTMLDivElement>(null);

  async function refresh() {
    setLoading(true);
    setError(null);
    try {
      const next = await getZeusEngineStatus();
      setStatus(next);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("加载引擎状态失败"));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!open) return;
    void refresh();
    const onPointerDown = (event: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const primaryDriver = status?.drivers.find((d) => d.available)?.name;
  const costLabel = status ? formatUsd(status.budget.total_cost_usd) : "$0.00";
  const pillLabel = primaryDriver
    ? `${t("引擎")} ${primaryDriver} · ${costLabel}`
    : `${t("引擎")} · ${costLabel}`;

  return (
    <div className="zeus-popover-wrap" ref={wrapRef}>
      <button
        type="button"
        id="zeus-engine-pill"
        className="btn btn-quiet zeus-topbar-pill"
        aria-expanded={open}
        aria-haspopup="dialog"
        onClick={() => setOpen((prev) => !prev)}
      >
        <span
          className="zeus-dot"
          data-tone={primaryDriver ? "ok" : "muted"}
          aria-hidden="true"
        />
        <span>{pillLabel}</span>
      </button>

      {open && (
        <div
          id="zeus-engine-popover"
          className="zeus-popover zeus-engine-popover"
          role="dialog"
          aria-label={t("引擎与预算状态")}
        >
          <header className="zeus-popover-head">
            <strong>{t("引擎与预算状态")}</strong>
            <button
              type="button"
              className="btn btn-quiet zeus-popover-close"
              onClick={() => setOpen(false)}
            >
              ×
            </button>
          </header>

          {loading && !status && (
            <p className="zeus-popover-muted">{t("正在加载引擎状态…")}</p>
          )}
          {error && (
            <p className="esc-error" role="alert">
              {error}
            </p>
          )}

          {status && (
            <div className="zeus-engine-sections">
              <div className="zeus-engine-section">
                <div className="zeus-section-label">{t("外部驱动")}</div>
                {status.drivers.length === 0 ? (
                  <p className="zeus-popover-muted">{t("无外部驱动")}</p>
                ) : (
                  <ul className="zeus-driver-list">
                    {status.drivers.map((driver) => (
                      <li key={driver.name} className="zeus-driver-row">
                        <span className="zeus-driver-name">
                          <span
                            className="zeus-dot"
                            data-tone={driver.available ? "ok" : "muted"}
                            aria-hidden="true"
                          />
                          <span>{driver.name}</span>
                        </span>
                        <span
                          className="zeus-driver-state"
                          data-available={driver.available ? "true" : "false"}
                        >
                          {driver.available ? t("可用") : t("不可用")}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>

              <div className="zeus-engine-section">
                <div className="zeus-section-label">{t("已配置模型提供方")}</div>
                {status.providers.length === 0 ? (
                  <p className="zeus-popover-muted">{t("未检测到已配置提供方")}</p>
                ) : (
                  <ul className="zeus-provider-list">
                    {status.providers.map((provider, idx) => {
                      const name =
                        typeof provider.name === "string"
                          ? provider.name
                          : typeof provider.provider === "string"
                            ? provider.provider
                            : `provider-${idx + 1}`;
                      const model =
                        typeof provider.model === "string"
                          ? provider.model
                          : typeof provider.default_model === "string"
                            ? provider.default_model
                            : "";
                      return (
                        <li key={`${name}-${idx}`} className="zeus-provider-row">
                          <span>{name}</span>
                          {model && <span className="zeus-meta-mono">{model}</span>}
                        </li>
                      );
                    })}
                  </ul>
                )}
              </div>

              <div className="zeus-engine-section">
                <div className="zeus-section-label">{t("预算汇总")}</div>
                <dl className="zeus-budget-grid">
                  <div>
                    <dt>{t("运行中 / 总运行")}</dt>
                    <dd>
                      {status.budget.active_runs} / {status.budget.total_runs}
                    </dd>
                  </div>
                  <div>
                    <dt>{t("累计费用")}</dt>
                    <dd>{formatUsd(status.budget.total_cost_usd)}</dd>
                  </div>
                  <div>
                    <dt>{t("总 Token")}</dt>
                    <dd>{formatTokens(status.budget.total_tokens)}</dd>
                  </div>
                  <div>
                    <dt>{t("缓存命中")}</dt>
                    <dd>{formatTokens(status.budget.total_cache_read_tokens)}</dd>
                  </div>
                </dl>
              </div>

              <div className="zeus-engine-home" title={status.olympus_home}>
                {status.olympus_home}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

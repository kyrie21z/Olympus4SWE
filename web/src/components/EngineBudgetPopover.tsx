/*
 * Engine & Budget Status Popover
 * Built on T3 Code MIT Popover/Button/Badge primitives (@base-ui/react + lucide-react).
 */
import { AlertCircle, Cpu, Server, Wallet, X } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { getZeusEngineStatus, type ZeusEngineStatusResponse } from "../api/zeusClient";
import { useT } from "../i18n";
import { UiBadge } from "./ui/badge";
import { Button } from "./ui/button";
import { Popover, PopoverClose, PopoverPopup, PopoverTitle, PopoverTrigger } from "./ui/popover";
import { Separator } from "./ui/separator";
import { StatusDot } from "./ui/status-dot";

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

  const refresh = useCallback(async () => {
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
  }, [t]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    if (open) void refresh();
  }, [open, refresh]);

  const primaryDriver = status?.drivers.find((d) => d.available)?.name;
  const costLabel = status ? formatUsd(status.budget.total_cost_usd) : "$0.00";
  const pillLabel = primaryDriver
    ? `${t("引擎")} ${primaryDriver} · ${costLabel}`
    : `${t("引擎")} · ${costLabel}`;

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        render={
          <Button
            type="button"
            id="zeus-engine-pill"
            variant="ghost"
            size="compact"
            className="gap-1.5 text-xs font-medium text-muted-foreground tabular-nums hover:text-foreground"
            aria-expanded={open}
            aria-haspopup="dialog"
          />
        }
      >
        <StatusDot tone={primaryDriver ? "ok" : "muted"} />
        <span className="truncate">{pillLabel}</span>
      </PopoverTrigger>

      <PopoverPopup
        id="zeus-engine-popover"
        align="end"
        side="bottom"
        sideOffset={8}
        role="dialog"
        aria-label={t("引擎与预算状态")}
        className="w-[min(360px,calc(100vw-1.5rem))] overflow-hidden p-0"
      >
        <header className="flex items-center justify-between gap-2 border-b border-border px-3.5 py-2.5">
          <div className="flex items-center gap-2">
            <Cpu className="size-3.5 text-muted-foreground" />
            <PopoverTitle className="text-xs font-semibold tracking-tight">
              {t("引擎与预算状态")}
            </PopoverTitle>
          </div>
          <PopoverClose
            render={
              <Button
                type="button"
                variant="ghost"
                size="icon-xs"
                aria-label={t("关闭")}
              />
            }
          >
            <X className="size-3.5" />
          </PopoverClose>
        </header>

        <div className="flex flex-col gap-3.5 p-3.5">
          {loading && !status && (
            <p className="text-xs text-muted-foreground">{t("正在加载引擎状态…")}</p>
          )}

          {error && (
            <div
              className="flex items-start gap-2 rounded-lg border border-error/30 bg-error-surface px-2.5 py-2 text-xs text-error-foreground"
              role="alert"
            >
              <AlertCircle className="mt-0.5 size-3.5 shrink-0" />
              <span>{error}</span>
            </div>
          )}

          {status && (
            <>
              <section className="flex flex-col gap-1.5">
                <div className="flex items-center gap-1.5 text-3xs font-semibold uppercase tracking-wider text-muted-foreground">
                  <Server className="size-3" />
                  <span>{t("外部驱动")}</span>
                </div>
                {status.drivers.length === 0 ? (
                  <p className="text-xs text-muted-foreground">{t("无外部驱动")}</p>
                ) : (
                  <ul className="m-0 flex list-none flex-col gap-1 p-0">
                    {status.drivers.map((driver) => (
                      <li
                        key={driver.name}
                        className="flex items-center justify-between gap-2 rounded-lg border border-border/70 bg-background px-2.5 py-1.5 text-xs"
                      >
                        <span className="inline-flex items-center gap-2 font-mono text-xs text-foreground">
                          <StatusDot tone={driver.available ? "ok" : "muted"} />
                          <span>{driver.name}</span>
                        </span>
                        <UiBadge
                          size="sm"
                          variant={driver.available ? "success" : "muted"}
                          data-available={driver.available ? "true" : "false"}
                        >
                          {driver.available ? t("可用") : t("不可用")}
                        </UiBadge>
                      </li>
                    ))}
                  </ul>
                )}
              </section>

              <Separator />

              <section className="flex flex-col gap-1.5">
                <div className="text-3xs font-semibold uppercase tracking-wider text-muted-foreground">
                  {t("已配置模型提供方")}
                </div>
                {status.providers.length === 0 ? (
                  <p className="text-xs text-muted-foreground">{t("未检测到已配置提供方")}</p>
                ) : (
                  <ul className="m-0 flex list-none flex-col gap-1 p-0">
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
                        <li
                          key={`${name}-${idx}`}
                          className="flex items-center justify-between gap-2 rounded-md bg-secondary/60 px-2.5 py-1.5 text-xs"
                        >
                          <span className="font-medium text-foreground">{name}</span>
                          {model && (
                            <span className="truncate font-mono text-2xs text-muted-foreground">
                              {model}
                            </span>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                )}
              </section>

              <Separator />

              <section className="flex flex-col gap-1.5">
                <div className="flex items-center gap-1.5 text-3xs font-semibold uppercase tracking-wider text-muted-foreground">
                  <Wallet className="size-3" />
                  <span>{t("预算汇总")}</span>
                </div>
                <dl className="m-0 grid grid-cols-2 gap-2">
                  <div className="rounded-lg border border-border/70 bg-background px-2.5 py-2">
                    <dt className="text-3xs font-medium text-muted-foreground">
                      {t("运行中 / 总运行")}
                    </dt>
                    <dd className="mt-0.5 font-semibold text-sm text-foreground tabular-nums">
                      {status.budget.active_runs} / {status.budget.total_runs}
                    </dd>
                  </div>
                  <div className="rounded-lg border border-border/70 bg-background px-2.5 py-2">
                    <dt className="text-3xs font-medium text-muted-foreground">
                      {t("累计费用")}
                    </dt>
                    <dd className="mt-0.5 font-semibold text-sm text-foreground tabular-nums">
                      {formatUsd(status.budget.total_cost_usd)}
                    </dd>
                  </div>
                  <div className="rounded-lg border border-border/70 bg-background px-2.5 py-2">
                    <dt className="text-3xs font-medium text-muted-foreground">
                      {t("总 Token")}
                    </dt>
                    <dd className="mt-0.5 font-semibold text-sm text-foreground tabular-nums">
                      {formatTokens(status.budget.total_tokens)}
                    </dd>
                  </div>
                  <div className="rounded-lg border border-border/70 bg-background px-2.5 py-2">
                    <dt className="text-3xs font-medium text-muted-foreground">
                      {t("缓存命中")}
                    </dt>
                    <dd className="mt-0.5 font-semibold text-sm text-foreground tabular-nums">
                      {formatTokens(status.budget.total_cache_read_tokens)}
                    </dd>
                  </div>
                </dl>
              </section>

              {status.olympus_home && (
                <div
                  className="truncate rounded-md bg-secondary/70 px-2 py-1 font-mono text-2xs text-muted-foreground"
                  title={status.olympus_home}
                >
                  {status.olympus_home}
                </div>
              )}
            </>
          )}
        </div>
      </PopoverPopup>
    </Popover>
  );
}

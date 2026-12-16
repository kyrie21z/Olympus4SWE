/*
 * Inline Composer Model & Engine Switcher Popover
 * Adapted from T3 Code / Magpie model-picker craft (@base-ui/react + lucide-react).
 * Lives directly inside the Zeus composer bar for 1-click provider/model switching,
 * while surfacing external driver availability and budget telemetry.
 */
import {
  AlertCircle,
  Check,
  ChevronDown,
  Cpu,
  Search,
  Server,
  Settings,
  Sparkles,
  Wallet,
  X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { getZeusEngineStatus, type ZeusEngineStatusResponse } from "../api/zeusClient";
import { useT } from "../i18n";
import { cn } from "../lib/cn";
import { updatePreferences, usePreferences } from "../state/preferences";
import { UiBadge } from "./ui/badge";
import { Button } from "./ui/button";
import { Popover, PopoverClose, PopoverPopup, PopoverTitle, PopoverTrigger } from "./ui/popover";
import { Separator } from "./ui/separator";
import { StatusDot } from "./ui/status-dot";

interface ProviderItem {
  id: string;
  dialect: string;
  defaultModel: string;
  configured: boolean;
}

function normalizeProviders(raw: Record<string, unknown>[]): ProviderItem[] {
  return raw.map((item, idx) => ({
    id: String(item.id ?? item.name ?? `provider-${idx}`),
    dialect: String(item.dialect ?? ""),
    defaultModel: String(item.default_model ?? item.model ?? ""),
    configured: Boolean(item.configured ?? item.available ?? false),
  }));
}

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

export interface ModelSwitcherPopoverProps {
  onOpenSettings?: () => void;
}

export function ModelSwitcherPopover({ onOpenSettings }: ModelSwitcherPopoverProps) {
  const t = useT();
  const prefs = usePreferences();
  const [open, setOpen] = useState(false);
  const [status, setStatus] = useState<ZeusEngineStatusResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [customModel, setCustomModel] = useState(prefs.defaultModel ?? "");
  const inFlightRef = useRef(false);

  const refresh = useCallback(async () => {
    if (inFlightRef.current) return;
    inFlightRef.current = true;
    setLoading(true);
    setError(null);
    try {
      const next = await getZeusEngineStatus();
      setStatus(next);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("加载引擎状态失败"));
    } finally {
      inFlightRef.current = false;
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    if (open) {
      void refresh();
      setCustomModel(prefs.defaultModel ?? "");
    }
  }, [open, prefs.defaultModel, refresh]);

  const providers = useMemo(
    () => (status ? normalizeProviders(status.providers) : []),
    [status],
  );

  const filteredProviders = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return providers;
    return providers.filter(
      (p) =>
        p.id.toLowerCase().includes(q) ||
        p.defaultModel.toLowerCase().includes(q) ||
        p.dialect.toLowerCase().includes(q),
    );
  }, [providers, query]);

  const primaryDriver = status?.drivers.find((d) => d.available)?.name ?? null;
  const activeConfigured = providers.find((p) => p.configured) ?? null;

  const triggerLabel = useMemo(() => {
    if (prefs.defaultModel) {
      return prefs.defaultProvider
        ? `${prefs.defaultProvider} · ${prefs.defaultModel}`
        : prefs.defaultModel;
    }
    if (prefs.defaultProvider) {
      const matched = providers.find((p) => p.id === prefs.defaultProvider);
      return matched?.defaultModel
        ? `${prefs.defaultProvider} · ${matched.defaultModel}`
        : prefs.defaultProvider;
    }
    if (activeConfigured?.defaultModel) {
      return `${t("自动")} · ${activeConfigured.defaultModel}`;
    }
    if (primaryDriver) {
      return `${t("自动模型")} · ${primaryDriver}`;
    }
    return t("切换模型");
  }, [activeConfigured, prefs.defaultModel, prefs.defaultProvider, primaryDriver, providers, t]);

  function selectAuto() {
    updatePreferences({ defaultProvider: null, defaultModel: null });
    setCustomModel("");
    setOpen(false);
  }

  function selectProvider(item: ProviderItem) {
    updatePreferences({
      defaultProvider: item.id,
      defaultModel: item.defaultModel || null,
    });
    setCustomModel(item.defaultModel);
    setOpen(false);
  }

  function applyCustomModel() {
    const trimmed = customModel.trim();
    updatePreferences({ defaultModel: trimmed || null });
    setOpen(false);
  }

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        render={
          <Button
            type="button"
            id="zeus-engine-pill"
            variant="ghost"
            size="compact"
            className="max-w-[175px] gap-1.5 rounded-lg px-2 text-xs font-medium text-muted-foreground hover:bg-accent hover:text-foreground sm:max-w-[260px]"
            aria-expanded={open}
            aria-haspopup="dialog"
            title={t("切换对话模型与查看外部驱动")}
          />
        }
      >
        <StatusDot tone={primaryDriver || activeConfigured ? "ok" : "muted"} />
        <span className="truncate font-mono text-2xs">{triggerLabel}</span>
        <ChevronDown className="size-3 shrink-0 opacity-70" />
      </PopoverTrigger>

      <PopoverPopup
        id="zeus-engine-popover"
        align="start"
        side="top"
        sideOffset={10}
        role="dialog"
        aria-label={t("切换模型与引擎状态")}
        className="w-[min(370px,calc(100vw-1.5rem))] overflow-hidden p-0"
      >
        <header className="flex items-center justify-between gap-2 border-b border-border px-3.5 py-2.5">
          <div className="flex items-center gap-2">
            <Cpu className="size-3.5 text-primary" />
            <PopoverTitle className="text-xs font-semibold tracking-tight">
              {t("模型切换与引擎")}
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

        {/* Search bar */}
        <div className="border-b border-border/70 px-3 py-2">
          <div className="relative">
            <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-primary/75" />
            <input
              type="search"
              id="model-picker-search"
              className="h-8 w-full rounded-lg border border-border bg-background pr-2.5 pl-8 text-xs text-foreground outline-none placeholder:text-muted-foreground focus:border-ring focus:ring-2 focus:ring-ring/20"
              placeholder={t("筛选提供方或模型名…")}
              value={query}
              onChange={(e) => setQuery(e.currentTarget.value)}
            />
          </div>
        </div>

        <div className="flex max-h-[340px] flex-col gap-3 overflow-y-auto p-3">
          {loading && !status && (
            <p className="text-xs text-muted-foreground">{t("正在探测模型提供方与外部驱动…")}</p>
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

          {/* Auto + Providers */}
          <section className="flex flex-col gap-1">
            <button
              type="button"
              data-model-option="auto"
              className={cn(
                "flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-xs transition-colors",
                !prefs.defaultProvider && !prefs.defaultModel
                  ? "bg-primary/10 text-foreground"
                  : "text-foreground hover:bg-accent",
              )}
              onClick={selectAuto}
            >
              <span className="inline-flex min-w-0 items-center gap-2">
                <Sparkles className="size-3.5 shrink-0 text-primary" />
                <span className="truncate font-medium">{t("自动选择（推荐）")}</span>
              </span>
              {!prefs.defaultProvider && !prefs.defaultModel && (
                <Check className="size-3.5 shrink-0 text-primary" />
              )}
            </button>

            {filteredProviders.map((provider) => {
              const selected = prefs.defaultProvider === provider.id;
              return (
                <button
                  key={provider.id}
                  type="button"
                  data-model-option={provider.id}
                  className={cn(
                    "flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors",
                    selected
                      ? "bg-primary/10 text-foreground"
                      : "text-foreground hover:bg-accent",
                  )}
                  onClick={() => selectProvider(provider)}
                >
                  <div className="flex min-w-0 items-center gap-2">
                    <StatusDot tone={provider.configured ? "ok" : "muted"} />
                    <div className="min-w-0">
                      <div className="flex items-center gap-1.5">
                        <span className="font-mono text-xs font-medium text-foreground">
                          {provider.id}
                        </span>
                        {!provider.configured && (
                          <span className="text-3xs text-muted-foreground">{t("未配置")}</span>
                        )}
                      </div>
                      <div className="truncate font-mono text-2xs text-muted-foreground">
                        {provider.defaultModel || provider.dialect}
                      </div>
                    </div>
                  </div>
                  {selected && <Check className="size-3.5 shrink-0 text-primary" />}
                </button>
              );
            })}
          </section>

          {/* Custom model input */}
          <section className="flex flex-col gap-1.5 rounded-lg border border-border/80 bg-background p-2.5">
            <label
              htmlFor="model-picker-custom"
              className="text-3xs font-semibold uppercase tracking-wider text-muted-foreground"
            >
              {t("自定义模型 ID")}
            </label>
            <div className="flex items-center gap-1.5">
              <input
                id="model-picker-custom"
                type="text"
                className="h-7 flex-1 rounded-md border border-border bg-card px-2 font-mono text-2xs text-foreground outline-none placeholder:text-muted-foreground focus:border-ring"
                placeholder={t("例如 claude-sonnet-4-5")}
                value={customModel}
                onChange={(e) => setCustomModel(e.currentTarget.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") applyCustomModel();
                }}
              />
              <Button type="button" size="xs" variant="outline" onClick={applyCustomModel}>
                {t("应用")}
              </Button>
            </div>
          </section>

          {status && (
            <>
              <Separator />
              <section className="flex flex-col gap-1.5">
                <div className="flex items-center gap-1.5 text-3xs font-semibold uppercase tracking-wider text-muted-foreground">
                  <Server className="size-3 text-primary" />
                  <span>{t("外部驱动")}</span>
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {status.drivers.map((driver) => (
                    <UiBadge
                      key={driver.name}
                      size="sm"
                      variant={driver.available ? "success" : "muted"}
                      data-available={driver.available ? "true" : "false"}
                    >
                      <StatusDot tone={driver.available ? "ok" : "muted"} className="size-1.5" />
                      <span className="font-mono">{driver.name}</span>
                    </UiBadge>
                  ))}
                </div>
              </section>

              <section className="flex items-center justify-between gap-2 text-2xs text-muted-foreground">
                <span className="inline-flex items-center gap-1 font-mono tabular-nums">
                  <Wallet className="size-3 text-primary" />
                  {formatUsd(status.budget.total_cost_usd)} · {formatTokens(status.budget.total_tokens)}{" "}
                  tok
                </span>
                {onOpenSettings && (
                  <button
                    type="button"
                    className="inline-flex cursor-pointer items-center gap-1 text-2xs font-medium text-primary hover:underline"
                    onClick={() => {
                      setOpen(false);
                      onOpenSettings();
                    }}
                  >
                    <Settings className="size-3" />
                    <span>{t("完整模型设置")}</span>
                  </button>
                )}
              </section>
            </>
          )}
        </div>
      </PopoverPopup>
    </Popover>
  );
}

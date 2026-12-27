/*
 * Inline Composer Model & Engine Switcher Popover
 * Linked Provider/Driver -> Model List -> Thinking Level quick switcher inside Zeus composer,
 * synchronized with persisted dual-tier role defaults ($OLYMPUS_HOME/model_defaults.json).
 */
import {
  AlertCircle,
  Brain,
  Check,
  ChevronDown,
  ChevronRight,
  Cpu,
  Search,
  Server,
  Settings,
  Sparkles,
  Wallet,
  X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { fetchProviders, getModelDefaults, updateModelDefaults } from "../api/client";
import type {
  ModelCatalogItem,
  ModelSlotConfig,
  ProviderStatus,
  RoleModelDefaults,
} from "../api/types";
import { getZeusEngineStatus, type ZeusEngineStatusResponse } from "../api/zeusClient";
import { useT } from "../i18n";
import { cn } from "../lib/cn";
import { updatePreferences, usePreferences } from "../state/preferences";
import { formatModelSlotSummary } from "./ModelSlotPicker";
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

export interface ModelSwitcherPopoverProps {
  onOpenSettings?: () => void;
}

export function ModelSwitcherPopover({ onOpenSettings }: ModelSwitcherPopoverProps) {
  const t = useT();
  const prefs = usePreferences();
  const [open, setOpen] = useState(false);
  const [status, setStatus] = useState<ZeusEngineStatusResponse | null>(null);
  const [catalog, setCatalog] = useState<ProviderStatus[]>([]);
  const [roleDefaults, setRoleDefaults] = useState<RoleModelDefaults | null>(null);
  const [selectedGroupId, setSelectedGroupId] = useState<string | null>(null);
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
      const [nextStatus, provRes, defaultsRes] = await Promise.all([
        getZeusEngineStatus(),
        fetchProviders().catch(() => null),
        getModelDefaults().catch(() => null),
      ]);
      setStatus(nextStatus);
      if (provRes?.providers) {
        setCatalog(provRes.providers);
      }
      if (defaultsRes?.defaults) {
        setRoleDefaults(defaultsRes.defaults);
      }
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

  const primarySlot = roleDefaults?.primary ?? null;
  const workerSlot = roleDefaults?.worker ?? null;

  useEffect(() => {
    if (open) {
      void refresh();
      setCustomModel(prefs.defaultModel ?? primarySlot?.model ?? "");
    }
  }, [open, prefs.defaultModel, primarySlot?.model, refresh]);

  const drivers = useMemo(
    () =>
      catalog
        .filter((item) => item.kind === "driver")
        .sort((a, b) => Number(Boolean(b.available)) - Number(Boolean(a.available))),
    [catalog],
  );

  const apiProviders = useMemo(
    () =>
      catalog
        .filter((item) => item.kind !== "driver")
        .sort((a, b) => Number(Boolean(b.configured)) - Number(Boolean(a.configured))),
    [catalog],
  );

  const activeEntry = useMemo(() => {
    const id =
      selectedGroupId ??
      (prefs.defaultProvider
        ? prefs.defaultProvider
        : primarySlot?.provider ?? drivers.find((d) => d.available)?.id ?? null);
    if (!id) return null;
    return catalog.find((item) => item.id === id) ?? null;
  }, [catalog, drivers, prefs.defaultProvider, primarySlot?.provider, selectedGroupId]);

  const filteredModels = useMemo(() => {
    const models = activeEntry?.models ?? [];
    const q = query.trim().toLowerCase();
    if (!q) return models;
    return models.filter(
      (item) =>
        item.id.toLowerCase().includes(q) ||
        item.label.toLowerCase().includes(q) ||
        (item.provider_prefix ?? "").toLowerCase().includes(q),
    );
  }, [activeEntry, query]);

  const primaryDriver =
    drivers.find((d) => d.available && d.supports_control_plane !== false)?.id ??
    status?.drivers.find((d) => d.available && d.name !== "antigravity")?.name ??
    null;
  const activeConfigured = apiProviders.find((p) => p.configured) ?? null;

  const triggerLabel = useMemo(() => {
    if (prefs.defaultModel) {
      return prefs.defaultProvider
        ? `${prefs.defaultProvider} · ${prefs.defaultModel}`
        : prefs.defaultModel;
    }
    if (prefs.defaultProvider) {
      const matched = apiProviders.find((p) => p.id === prefs.defaultProvider);
      return matched?.default_model
        ? `${prefs.defaultProvider} · ${matched.default_model}`
        : prefs.defaultProvider;
    }
    if (primarySlot && primarySlot.kind !== "auto") {
      return formatModelSlotSummary(primarySlot, t("自动选择"));
    }
    if (activeConfigured?.default_model) {
      return `${t("自动")} · ${activeConfigured.default_model}`;
    }
    if (primaryDriver) {
      return `${t("自动模型")} · ${primaryDriver}`;
    }
    return t("切换模型");
  }, [
    activeConfigured,
    apiProviders,
    prefs.defaultModel,
    prefs.defaultProvider,
    primaryDriver,
    primarySlot,
    t,
  ]);

  async function selectAuto() {
    updatePreferences({ defaultProvider: null, defaultModel: null });
    setCustomModel("");
    try {
      const res = await updateModelDefaults({
        primary: { kind: "auto", provider: null, model: null, thinking_level: null },
      });
      setRoleDefaults(res.defaults);
    } catch {
      // Keep local preference updated even if offline.
    }
    setOpen(false);
  }

  async function selectModelFromEntry(entry: ProviderStatus, model: ModelCatalogItem) {
    const kind: "api" | "driver" = entry.kind === "driver" ? "driver" : "api";
    const isWorkerOnlyDriver = kind === "driver" && entry.supports_control_plane === false;
    const baseSlot = isWorkerOnlyDriver ? workerSlot : primarySlot;
    const currentThinking =
      baseSlot?.provider === entry.id ? baseSlot.thinking_level ?? null : null;
    const supported = model.options?.[0]?.values ?? [];
    const nextThinking = currentThinking && supported.includes(currentThinking) ? currentThinking : null;
    const nextSlot: ModelSlotConfig = {
      kind,
      provider: entry.id,
      model: model.id,
      thinking_level: nextThinking,
    };
    if (isWorkerOnlyDriver) {
      try {
        const res = await updateModelDefaults({ worker: nextSlot });
        setRoleDefaults(res.defaults);
      } catch {
        // Non-blocking fallback.
      }
      setOpen(false);
      return;
    }
    if (kind === "api") {
      updatePreferences({ defaultProvider: entry.id, defaultModel: model.id });
    } else {
      updatePreferences({ defaultProvider: null, defaultModel: null });
    }
    try {
      const res = await updateModelDefaults({ primary: nextSlot });
      setRoleDefaults(res.defaults);
    } catch {
      // Non-blocking fallback.
    }
    setOpen(false);
  }

  async function selectThinking(level: string | null) {
    if (!primarySlot || primarySlot.kind === "auto") return;
    try {
      const res = await updateModelDefaults({
        primary: { ...primarySlot, thinking_level: level },
      });
      setRoleDefaults(res.defaults);
    } catch {
      // Ignore offline errors.
    }
  }

  function applyCustomModel() {
    const trimmed = customModel.trim();
    updatePreferences({ defaultModel: trimmed || null });
    setOpen(false);
  }

  const activePrimaryModelObj = useMemo(() => {
    const p = primarySlot;
    if (!p || p.kind === "auto" || !p.provider || !p.model) return null;
    const entry = catalog.find((c) => c.id === p.provider);
    return entry?.models?.find((m) => m.id === p.model) ?? null;
  }, [catalog, primarySlot]);

  const activeThinkingOption = activePrimaryModelObj?.options?.[0] ?? null;

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        render={
          <Button
            type="button"
            id="zeus-engine-pill"
            variant="ghost"
            size="compact"
            className="max-w-[190px] gap-1.5 rounded-lg px-2 text-xs font-medium text-muted-foreground hover:bg-accent hover:text-foreground sm:max-w-[290px]"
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
        className="w-[min(410px,calc(100vw-1.5rem))] overflow-hidden p-0"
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
              placeholder={t("搜索模型或提供方前缀…")}
              value={query}
              onChange={(e) => setQuery(e.currentTarget.value)}
            />
          </div>
        </div>

        <div className="flex max-h-[440px] flex-col gap-3 overflow-y-auto p-3">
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

          {/* Auto + Provider/Driver Chips */}
          <section className="flex flex-wrap gap-1.5">
            <button
              type="button"
              data-model-option="auto"
              className={cn(
                "inline-flex h-7 cursor-pointer items-center gap-1 rounded-md border px-2 text-2xs font-medium transition-colors",
                !prefs.defaultProvider &&
                  !prefs.defaultModel &&
                  (!primarySlot || primarySlot.kind === "auto")
                  ? "border-primary bg-primary/10 text-foreground"
                  : "border-border bg-background text-muted-foreground hover:text-foreground",
              )}
              onClick={() => void selectAuto()}
            >
              <Sparkles className="size-3 text-primary" />
              <span>{t("自动选择")}</span>
            </button>

            {[...drivers, ...apiProviders].map((entry) => {
              const isSelectedTab = activeEntry?.id === entry.id;
              const isOk = entry.kind === "driver" ? Boolean(entry.available) : Boolean(entry.configured);
              return (
                <button
                  key={`${entry.kind}:${entry.id}`}
                  type="button"
                  data-model-option={entry.id}
                  className={cn(
                    "inline-flex h-7 cursor-pointer items-center gap-1 rounded-md border px-2 font-mono text-2xs transition-colors",
                    isSelectedTab
                      ? "border-primary bg-primary/10 font-medium text-foreground"
                      : isOk
                        ? "border-border bg-background text-foreground hover:bg-accent"
                        : "border-border/60 bg-background/50 text-muted-foreground opacity-65 hover:opacity-100",
                  )}
                  onClick={() => setSelectedGroupId(entry.id)}
                >
                  <StatusDot tone={isOk ? "ok" : "muted"} className="size-1.5" />
                  <span>{entry.id}</span>
                  {(entry.models?.length ?? 0) > 0 && (
                    <span className="text-3xs text-muted-foreground tabular-nums">
                      {entry.models?.length}
                    </span>
                  )}
                </button>
              );
            })}
          </section>

          {/* Models inside selected Provider / Driver */}
          {activeEntry && (
            <section className="flex flex-col gap-1">
              <div className="flex items-center justify-between px-1 text-3xs font-semibold uppercase tracking-wider text-muted-foreground">
                <span className="inline-flex items-center gap-1">
                  {activeEntry.kind === "driver" ? (
                    <Server className="size-3 text-primary" />
                  ) : (
                    <Cpu className="size-3 text-primary" />
                  )}
                  <span>{activeEntry.label || activeEntry.id}</span>
                </span>
                <span>
                  {activeEntry.kind === "driver"
                    ? activeEntry.available
                      ? activeEntry.supports_control_plane === false
                        ? t("仅编码 Worker")
                        : t("外部驱动")
                      : t("未安装")
                    : activeEntry.configured
                      ? t("已配置")
                      : t("未配置")}
                </span>
              </div>

              {activeEntry.kind === "driver" && activeEntry.supports_control_plane === false && (
                <div className="flex items-start gap-1.5 rounded-lg border border-border/80 bg-secondary/50 px-2.5 py-1.5 text-2xs text-muted-foreground">
                  <AlertCircle className="mt-0.5 size-3 shrink-0 text-primary" />
                  <span>
                    {t(
                      "该驱动暂不支持主控只读/禁工具隔离，点击下方模型将设为编码 Worker 默认模型。",
                    )}
                  </span>
                </div>
              )}

              {filteredModels.length > 0 ? (
                <div className="flex max-h-[175px] flex-col gap-1 overflow-y-auto">
                  {filteredModels.map((model) => {
                    const isWorkerOnlyDriver =
                      activeEntry.kind === "driver" && activeEntry.supports_control_plane === false;
                    const isActive = isWorkerOnlyDriver
                      ? workerSlot?.provider === activeEntry.id && workerSlot?.model === model.id
                      : (prefs.defaultProvider === activeEntry.id &&
                          prefs.defaultModel === model.id) ||
                        (primarySlot?.provider === activeEntry.id &&
                          primarySlot?.model === model.id);
                    return (
                      <button
                        key={model.id}
                        type="button"
                        className={cn(
                          "flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors",
                          isActive
                            ? "bg-primary/10 text-foreground"
                            : "text-foreground hover:bg-accent",
                        )}
                        onClick={() => void selectModelFromEntry(activeEntry, model)}
                      >
                        <div className="flex min-w-0 flex-col">
                          <span className="truncate font-mono text-xs font-medium">
                            {model.label}
                          </span>
                          <span className="flex items-center gap-1.5 text-3xs text-muted-foreground">
                            {model.provider_prefix && (
                              <span className="font-mono">{model.provider_prefix}</span>
                            )}
                            {model.context_window && (
                              <span className="font-mono tabular-nums">{model.context_window}</span>
                            )}
                            {model.supports_thinking && (
                              <span className="inline-flex items-center gap-0.5 text-primary/90">
                                <Brain className="size-2.5" />
                                {t("思考")}
                              </span>
                            )}
                          </span>
                        </div>
                        {isActive && <Check className="size-3.5 shrink-0 text-primary" />}
                      </button>
                    );
                  })}
                </div>
              ) : (
                <p className="rounded-lg border border-dashed border-border/70 px-2.5 py-2 text-2xs text-muted-foreground">
                  {activeEntry.error || t("暂无可用模型列表")}
                </p>
              )}
            </section>
          )}

          {/* Quick thinking level pills for active primary model */}
          {activeThinkingOption && activeThinkingOption.values && activeThinkingOption.values.length > 0 && (
            <section className="flex flex-col gap-1.5 rounded-lg border border-border/70 bg-background/70 p-2">
              <div className="flex items-center justify-between text-3xs font-semibold uppercase tracking-wider text-muted-foreground">
                <span className="inline-flex items-center gap-1">
                  <Brain className="size-3 text-primary" />
                  <span>{t("思考档位")}</span>
                </span>
                <span className="font-mono text-foreground">
                  {primarySlot?.thinking_level || t("默认")}
                </span>
              </div>
              <div className="flex flex-wrap gap-1">
                <button
                  type="button"
                  className={cn(
                    "cursor-pointer rounded border px-1.5 py-0.5 font-mono text-3xs transition-colors",
                    !primarySlot?.thinking_level
                      ? "border-primary bg-primary/10 text-foreground"
                      : "border-border text-muted-foreground hover:text-foreground",
                  )}
                  onClick={() => void selectThinking(null)}
                >
                  {t("默认")}
                </button>
                {activeThinkingOption.values.map((lvl) => (
                  <button
                    key={lvl}
                    type="button"
                    className={cn(
                      "cursor-pointer rounded border px-1.5 py-0.5 font-mono text-3xs transition-colors",
                      primarySlot?.thinking_level === lvl
                        ? "border-primary bg-primary/10 text-foreground"
                        : "border-border text-muted-foreground hover:text-foreground",
                    )}
                    onClick={() => void selectThinking(lvl)}
                  >
                    {lvl}
                  </button>
                ))}
              </div>
            </section>
          )}

          {/* Custom model fallback (kept open for direct inline override & keyboard access) */}
          <details open className="group rounded-lg border border-border/70 bg-background px-2.5 py-2">
            <summary className="flex cursor-pointer list-none items-center gap-1 text-2xs font-medium text-muted-foreground hover:text-foreground">
              <ChevronRight className="size-3 transition-transform group-open:rotate-90" />
              <span>{t("自定义模型 ID（兜底覆盖）")}</span>
            </summary>
            <div className="mt-2 flex items-center gap-1.5">
              <input
                id="model-picker-custom"
                type="text"
                className="h-7 flex-1 rounded-md border border-border bg-card px-2 font-mono text-2xs text-foreground outline-none placeholder:text-muted-foreground focus:border-ring"
                placeholder={t("输入任意自定义模型 ID…")}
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
          </details>

          {status && (
            <>
              <Separator />
              <section className="flex items-center justify-between gap-2 text-2xs text-muted-foreground">
                <span className="inline-flex items-center gap-1 font-mono tabular-nums">
                  <Wallet className="size-3 text-primary" />
                  {formatUsd(status.budget.total_cost_usd)} ·{" "}
                  {formatTokens(status.budget.total_tokens)} tok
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
                    <span>{t("配置双档默认模型")}</span>
                  </button>
                )}
              </section>
              {workerSlot && (
                <div className="flex flex-wrap items-center gap-1.5 text-3xs text-muted-foreground">
                  <UiBadge size="sm" variant="muted">
                    {t("执行")}: {formatModelSlotSummary(workerSlot, t("自动选择"))}
                  </UiBadge>
                </div>
              )}
            </>
          )}
        </div>
      </PopoverPopup>
    </Popover>
  );
}

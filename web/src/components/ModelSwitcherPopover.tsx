/*
 * T3 Code Style Inline Composer Model & Thinking Switcher
 * - Trigger A (#zeus-engine-pill): [<ProviderIcon> model ▾] -> compact icon-rail + single-scroll model list
 * - Trigger B (#zeus-thinking-pill): independent [Brain High ▾] dropdown when active model supports reasoning
 * - Synchronized with persisted dual-tier role defaults ($OLYMPUS_HOME/model_defaults.json)
 */
import {
  AlertCircle,
  Brain,
  Check,
  ChevronDown,
  ChevronRight,
  Search,
  Settings,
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
import {
  buildModelSections,
  findThinkingOption,
  flattenModelRows,
  formatThinkingLevelLabel,
  isProviderReady,
  partitionProviders,
  resolveActiveProvider,
  resolveActiveThinkingState,
  resolveTriggerDisplay,
  stepHighlightIndex,
} from "../lib/modelSwitcher";
import { updatePreferences, usePreferences } from "../state/preferences";
import { ProviderIcon } from "./ProviderIcon";
import { Button } from "./ui/button";
import { Popover, PopoverPopup, PopoverTrigger } from "./ui/popover";

function formatUsd(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return "$0.00";
  if (value < 0.01) return `$${value.toFixed(4)}`;
  return `$${value.toFixed(2)}`;
}

export interface ModelSwitcherPopoverProps {
  onOpenSettings?: () => void;
}

export function ModelSwitcherPopover({ onOpenSettings }: ModelSwitcherPopoverProps) {
  const t = useT();
  const prefs = usePreferences();
  const [modelOpen, setModelOpen] = useState(false);
  const [thinkingOpen, setThinkingOpen] = useState(false);
  const [status, setStatus] = useState<ZeusEngineStatusResponse | null>(null);
  const [catalog, setCatalog] = useState<ProviderStatus[]>([]);
  const [roleDefaults, setRoleDefaults] = useState<RoleModelDefaults | null>(null);
  const [selectedGroupId, setSelectedGroupId] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [highlightIndex, setHighlightIndex] = useState(-1);
  const [customExpanded, setCustomExpanded] = useState(false);
  const [customModel, setCustomModel] = useState(prefs.defaultModel ?? "");

  const inFlightRef = useRef(false);
  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const customInputRef = useRef<HTMLInputElement | null>(null);
  const rowRefs = useRef<Array<HTMLButtonElement | null>>([]);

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
    if (modelOpen) {
      setThinkingOpen(false);
      void refresh();
      setCustomModel(prefs.defaultModel ?? primarySlot?.model ?? "");
      setHighlightIndex(-1);
      requestAnimationFrame(() => {
        searchInputRef.current?.focus();
      });
    } else {
      setQuery("");
      setCustomExpanded(false);
      setHighlightIndex(-1);
    }
  }, [modelOpen, prefs.defaultModel, primarySlot?.model, refresh]);

  useEffect(() => {
    if (customExpanded) {
      requestAnimationFrame(() => {
        customInputRef.current?.focus();
      });
    }
  }, [customExpanded]);

  const partition = useMemo(() => partitionProviders(catalog), [catalog]);

  const activeEntry = useMemo(
    () =>
      resolveActiveProvider({
        catalog,
        selectedGroupId,
        defaultProvider: prefs.defaultProvider,
        primarySlot,
      }),
    [catalog, prefs.defaultProvider, primarySlot, selectedGroupId],
  );

  const isSearching = query.trim().length > 0;

  const sections = useMemo(
    () =>
      buildModelSections({
        catalog,
        activeEntry,
        query,
        defaultProvider: prefs.defaultProvider,
        defaultModel: prefs.defaultModel,
        primarySlot,
        workerSlot,
      }),
    [
      activeEntry,
      catalog,
      prefs.defaultModel,
      prefs.defaultProvider,
      primarySlot,
      query,
      workerSlot,
    ],
  );

  const flatRows = useMemo(() => flattenModelRows(sections), [sections]);

  useEffect(() => {
    if (flatRows.length === 0) {
      setHighlightIndex(-1);
      return;
    }
    if (highlightIndex >= flatRows.length) {
      setHighlightIndex(0);
    }
  }, [flatRows.length, highlightIndex]);

  useEffect(() => {
    if (highlightIndex < 0) return;
    rowRefs.current[highlightIndex]?.scrollIntoView({ block: "nearest" });
  }, [highlightIndex]);

  const primaryDriver = useMemo(() => {
    const readyControlPlane = partition.ready.find(
      (item) => item.kind === "driver" && item.supports_control_plane !== false,
    );
    if (readyControlPlane) return readyControlPlane.id;
    return (
      status?.drivers.find((d) => d.available && d.name !== "antigravity")?.name ?? null
    );
  }, [partition.ready, status?.drivers]);

  const trigger = useMemo(
    () =>
      resolveTriggerDisplay({
        catalog,
        primarySlot,
        defaultProvider: prefs.defaultProvider,
        defaultModel: prefs.defaultModel,
        primaryDriver,
        autoLabel: t("自动选择"),
        autoShortLabel: t("自动"),
        fallbackLabel: t("切换模型"),
      }),
    [
      catalog,
      prefs.defaultModel,
      prefs.defaultProvider,
      primaryDriver,
      primarySlot,
      t,
    ],
  );

  const thinkingState = useMemo(
    () =>
      resolveActiveThinkingState({
        catalog,
        primarySlot,
        defaultProvider: prefs.defaultProvider,
        defaultModel: prefs.defaultModel,
        defaultLabel: t("默认"),
      }),
    [catalog, prefs.defaultModel, prefs.defaultProvider, primarySlot, t],
  );

  const isAutoSelected =
    !prefs.defaultProvider &&
    !prefs.defaultModel &&
    (!primarySlot || primarySlot.kind === "auto");

  async function selectAuto() {
    updatePreferences({ defaultProvider: null, defaultModel: null });
    setCustomModel("");
    setSelectedGroupId(null);
    try {
      const res = await updateModelDefaults({
        primary: { kind: "auto", provider: null, model: null, thinking_level: null },
      });
      setRoleDefaults(res.defaults);
    } catch {
      // Keep local preference updated even if offline.
    }
    setModelOpen(false);
  }

  async function selectModelFromEntry(entry: ProviderStatus, model: ModelCatalogItem) {
    const kind: "api" | "driver" = entry.kind === "driver" ? "driver" : "api";
    const isWorkerOnlyDriver = kind === "driver" && entry.supports_control_plane === false;
    const baseSlot = isWorkerOnlyDriver ? workerSlot : primarySlot;
    const currentThinking =
      baseSlot?.provider === entry.id ? baseSlot.thinking_level ?? null : null;
    const supported = findThinkingOption(model)?.values ?? [];
    const nextThinking =
      currentThinking && supported.includes(currentThinking) ? currentThinking : null;
    const nextSlot: ModelSlotConfig = {
      kind,
      provider: entry.id,
      model: model.id,
      thinking_level: nextThinking,
    };
    setSelectedGroupId(entry.id);
    if (isWorkerOnlyDriver) {
      try {
        const res = await updateModelDefaults({ worker: nextSlot });
        setRoleDefaults(res.defaults);
      } catch {
        // Non-blocking fallback.
      }
      setModelOpen(false);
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
    setModelOpen(false);
  }

  async function selectThinking(level: string | null) {
    let baseSlot: ModelSlotConfig | null = null;
    if (primarySlot && primarySlot.kind !== "auto") {
      baseSlot = primarySlot;
    } else if (prefs.defaultProvider && prefs.defaultModel) {
      baseSlot = {
        kind: "api",
        provider: prefs.defaultProvider,
        model: prefs.defaultModel,
        thinking_level: null,
      };
    }
    if (!baseSlot) return;
    setThinkingOpen(false);
    try {
      const res = await updateModelDefaults({
        primary: { ...baseSlot, thinking_level: level },
      });
      setRoleDefaults(res.defaults);
    } catch {
      // Ignore offline errors.
    }
  }

  function applyCustomModel() {
    const trimmed = customModel.trim();
    updatePreferences({ defaultModel: trimmed || null });
    setModelOpen(false);
  }

  function handleSearchKeyDown(e: React.KeyboardEvent<HTMLInputElement>) {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setHighlightIndex((prev) => stepHighlightIndex(prev, 1, flatRows.length));
      return;
    }
    if (e.key === "ArrowUp") {
      e.preventDefault();
      setHighlightIndex((prev) => stepHighlightIndex(prev, -1, flatRows.length));
      return;
    }
    if (e.key === "Enter" && flatRows.length > 0) {
      e.preventDefault();
      const target = flatRows[highlightIndex >= 0 ? highlightIndex : 0];
      if (target) {
        void selectModelFromEntry(target.provider, target.model);
      }
      return;
    }
    if (e.key === "Escape" && query.length > 0) {
      e.preventDefault();
      e.stopPropagation();
      setQuery("");
      setHighlightIndex(-1);
    }
  }

  function providerStatusHint(entry: ProviderStatus): string {
    if (entry.kind === "driver") {
      if (!entry.available) return t("未安装");
      return entry.supports_control_plane === false ? t("仅编码 Worker") : t("外部驱动");
    }
    return entry.configured ? t("已配置") : t("未配置");
  }

  function providerTooltip(entry: ProviderStatus): string {
    const name = entry.label || entry.id;
    const count = entry.models?.length ?? 0;
    const ready = isProviderReady(entry);
    if (!ready) return `${name} · ${providerStatusHint(entry)}`;
    return count > 0 ? `${name} · ${count}` : name;
  }

  let runningRowIndex = -1;

  return (
    <div className="inline-flex min-w-0 items-center gap-1" data-testid="composer-model-controls">
      {/* Trigger A: Model Picker */}
      <Popover open={modelOpen} onOpenChange={setModelOpen}>
        <PopoverTrigger
          render={
            <Button
              type="button"
              id="zeus-engine-pill"
              variant="ghost"
              size="compact"
              className="group max-w-[190px] gap-1.5 rounded-md px-2 text-xs font-medium text-foreground hover:bg-accent motion-safe:active:scale-[0.97] sm:max-w-[250px]"
              aria-expanded={modelOpen}
              aria-haspopup="dialog"
              title={t("切换对话模型与查看外部驱动")}
            />
          }
        >
          <ProviderIcon
            providerId={trigger.providerId}
            className={cn(
              "size-3.5 shrink-0",
              trigger.isHealthy ? "text-foreground" : "text-muted-foreground/60",
            )}
          />
          <span className="truncate">{trigger.label}</span>
          <ChevronDown className="size-3 shrink-0 text-muted-foreground opacity-45 transition-opacity group-hover:opacity-85" />
        </PopoverTrigger>

        <PopoverPopup
          id="zeus-engine-popover"
          align="start"
          side="top"
          sideOffset={8}
          role="dialog"
          aria-label={t("切换模型与引擎状态")}
          className="flex max-h-[min(432px,calc(100vh-96px))] w-[min(436px,calc(100vw-1.5rem))] flex-col overflow-hidden p-0"
        >
          {/* Minimal Borderless Top Search */}
          <div className="flex shrink-0 items-center gap-2 border-b border-border/70 px-3 py-2">
            <Search className="size-3.5 shrink-0 text-muted-foreground" />
            <input
              ref={searchInputRef}
              type="text"
              role="searchbox"
              id="model-picker-search"
              className="h-6 min-w-0 flex-1 bg-transparent text-xs text-foreground outline-none placeholder:text-muted-foreground"
              placeholder={t("搜索模型或引擎…")}
              value={query}
              onChange={(e) => {
                setQuery(e.currentTarget.value);
                setHighlightIndex(0);
              }}
              onKeyDown={handleSearchKeyDown}
            />
            {query && (
              <button
                type="button"
                aria-label={t("清空搜索")}
                className="inline-flex size-5 shrink-0 cursor-pointer items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground"
                onClick={() => {
                  setQuery("");
                  setHighlightIndex(-1);
                  searchInputRef.current?.focus();
                }}
              >
                <X className="size-3" />
              </button>
            )}
          </div>

          {error && (
            <div
              className="flex shrink-0 items-center gap-2 border-b border-border/60 bg-error-surface px-3 py-1.5 text-2xs text-error-foreground"
              role="alert"
            >
              <AlertCircle className="size-3.5 shrink-0" />
              <span className="truncate">{error}</span>
            </div>
          )}

          {/* Main Body: Compact Icon Rail + Single-Scroll Model List */}
          <div className="flex min-h-0 flex-1 flex-col overflow-hidden sm:flex-row">
            {/* Compact Icon Rail (Horizontal strip on <640px, 46px vertical tonal rail on desktop) */}
            <nav
              aria-label={t("引擎与模型提供方")}
              className="flex shrink-0 items-center gap-1 overflow-x-auto border-b border-border/60 bg-secondary/40 px-2 py-1.5 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden sm:w-[46px] sm:flex-col sm:overflow-x-hidden sm:overflow-y-auto sm:border-r sm:border-b-0 sm:px-0 sm:py-2"
            >
              {/* Auto icon button */}
              <button
                type="button"
                data-model-option="auto"
                title={t("自动选择")}
                aria-label={t("自动选择")}
                aria-pressed={isAutoSelected}
                className={cn(
                  "relative inline-flex size-7 shrink-0 cursor-pointer items-center justify-center rounded-md transition-[color,background-color,scale] duration-150 motion-safe:active:scale-[0.95]",
                  isAutoSelected
                    ? "bg-accent text-foreground"
                    : "text-muted-foreground hover:bg-accent/70 hover:text-foreground",
                )}
                onClick={() => void selectAuto()}
              >
                <ProviderIcon providerId="auto" className="size-4" />
                <span className="sr-only">{t("自动选择")}</span>
              </button>

              {partition.ready.length > 0 && (
                <span
                  aria-hidden="true"
                  className="h-4 w-px shrink-0 bg-border/70 sm:my-0.5 sm:h-px sm:w-5"
                />
              )}

              {/* Ready providers */}
              {partition.ready.map((entry) => {
                const isSelected = !isSearching && activeEntry?.id === entry.id;
                return (
                  <button
                    key={`${entry.kind}:${entry.id}`}
                    type="button"
                    data-model-option={entry.id}
                    title={providerTooltip(entry)}
                    aria-label={providerTooltip(entry)}
                    aria-pressed={isSelected}
                    className={cn(
                      "relative inline-flex size-7 shrink-0 cursor-pointer items-center justify-center rounded-md transition-[color,background-color,scale] duration-150 motion-safe:active:scale-[0.95]",
                      isSelected
                        ? "bg-accent text-foreground"
                        : "text-muted-foreground hover:bg-accent/70 hover:text-foreground",
                    )}
                    onClick={() => {
                      setSelectedGroupId(entry.id);
                      if (query) setQuery("");
                      setHighlightIndex(-1);
                    }}
                  >
                    <ProviderIcon providerId={entry.id} className="size-4" />
                    <span
                      aria-hidden="true"
                      className="pointer-events-none absolute right-0.5 bottom-0.5 size-1.5 rounded-full bg-success"
                    />
                    <span className="sr-only">{entry.id}</span>
                  </button>
                );
              })}

              {/* Unavailable providers muted below a 1px hairline */}
              {partition.unavailable.length > 0 && (
                <>
                  <span
                    aria-hidden="true"
                    className="h-4 w-px shrink-0 bg-border/60 sm:my-0.5 sm:h-px sm:w-5"
                  />
                  {partition.unavailable.map((entry) => {
                    const isSelected = !isSearching && activeEntry?.id === entry.id;
                    return (
                      <button
                        key={`${entry.kind}:${entry.id}`}
                        type="button"
                        data-model-option={entry.id}
                        title={providerTooltip(entry)}
                        aria-label={providerTooltip(entry)}
                        aria-pressed={isSelected}
                        className={cn(
                          "relative inline-flex size-7 shrink-0 cursor-pointer items-center justify-center rounded-md transition-[color,background-color,scale] duration-150 motion-safe:active:scale-[0.95]",
                          isSelected
                            ? "bg-accent text-foreground opacity-90"
                            : "text-muted-foreground opacity-40 hover:bg-accent hover:opacity-80",
                        )}
                        onClick={() => {
                          setSelectedGroupId(entry.id);
                          if (query) setQuery("");
                          setHighlightIndex(-1);
                        }}
                      >
                        <ProviderIcon providerId={entry.id} className="size-4" />
                        <span className="sr-only">{entry.id}</span>
                      </button>
                    );
                  })}
                </>
              )}
            </nav>

            {/* Right Model Pane: Single Scroll Container */}
            <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
              {/* Slim Context Bar */}
              <div className="flex h-8 shrink-0 items-center justify-between gap-2 border-b border-border/50 px-3">
                {isSearching ? (
                  <>
                    <span className="truncate text-2xs font-medium text-foreground">
                      {t("跨引擎搜索结果")}
                    </span>
                    <span className="font-mono text-3xs text-muted-foreground tabular-nums">
                      {flatRows.length}
                    </span>
                  </>
                ) : activeEntry ? (
                  <>
                    <span className="inline-flex min-w-0 items-center gap-1.5">
                      <ProviderIcon
                        providerId={activeEntry.id}
                        className="size-3.5 shrink-0 text-muted-foreground"
                      />
                      <span className="truncate text-2xs font-medium text-foreground">
                        {activeEntry.label || activeEntry.id}
                      </span>
                    </span>
                    <span className="shrink-0 font-mono text-3xs text-muted-foreground tabular-nums">
                      {(activeEntry.models?.length ?? 0) > 0
                        ? `${activeEntry.models?.length} · ${providerStatusHint(activeEntry)}`
                        : providerStatusHint(activeEntry)}
                    </span>
                  </>
                ) : (
                  <span className="text-2xs text-muted-foreground">
                    {loading ? t("正在探测模型提供方与外部驱动…") : t("暂无可用模型列表")}
                  </span>
                )}
              </div>

              {!isSearching &&
                activeEntry?.kind === "driver" &&
                activeEntry.supports_control_plane === false && (
                  <div className="shrink-0 border-b border-border/50 bg-secondary/45 px-3 py-1.5 text-3xs text-muted-foreground">
                    {t(
                      "该驱动暂不支持主控只读/禁工具隔离，点击下方模型将设为编码 Worker 默认模型。",
                    )}
                  </div>
                )}

              {/* The ONLY scrollable pane in the popover */}
              <div
                id="model-picker-list"
                role="listbox"
                aria-label={t("可选模型列表")}
                className="min-h-[168px] max-h-[304px] flex-1 overflow-y-auto px-1.5 py-1.5"
              >
                {loading && !status && flatRows.length === 0 ? (
                  <p className="px-2 py-4 text-center text-2xs text-muted-foreground">
                    {t("正在探测模型提供方与外部驱动…")}
                  </p>
                ) : flatRows.length === 0 ? (
                  <p className="px-2 py-6 text-center text-2xs text-muted-foreground">
                    {isSearching
                      ? t("没有匹配的模型，请调整关键词。")
                      : activeEntry?.error || t("暂无可用模型列表")}
                  </p>
                ) : (
                  sections.map((section) => (
                    <div key={section.key} className="mb-1 last:mb-0">
                      {section.label && (
                        <div className="px-2 pt-1.5 pb-0.5 font-mono text-3xs font-medium tracking-wide text-muted-foreground/80">
                          {section.label}
                        </div>
                      )}
                      {section.rows.map((row) => {
                        runningRowIndex += 1;
                        const rowIdx = runningRowIndex;
                        const isHighlighted = rowIdx === highlightIndex;
                        return (
                          <button
                            key={row.key}
                            ref={(el) => {
                              rowRefs.current[rowIdx] = el;
                            }}
                            type="button"
                            role="option"
                            aria-selected={row.isActive}
                            data-model-item={row.model.id}
                            data-model-provider={row.provider.id}
                            className={cn(
                              "flex h-8 w-full cursor-pointer items-center justify-between gap-2 rounded-md px-2 text-left",
                              row.isActive
                                ? "bg-accent font-medium text-foreground"
                                : isHighlighted
                                  ? "bg-accent/70 text-foreground"
                                  : "text-foreground hover:bg-accent/70",
                            )}
                            onMouseEnter={() => setHighlightIndex(rowIdx)}
                            onClick={() => void selectModelFromEntry(row.provider, row.model)}
                          >
                            <span className="flex min-w-0 items-center gap-2">
                              {isSearching && (
                                <ProviderIcon
                                  providerId={row.provider.id}
                                  className="size-3.5 shrink-0 text-muted-foreground"
                                />
                              )}
                              <span className="truncate font-mono text-xs">{row.model.label}</span>
                            </span>

                            <span className="flex shrink-0 items-center gap-1.5">
                              {row.model.context_window && (
                                <span className="font-mono text-3xs text-muted-foreground tabular-nums">
                                  {row.model.context_window}
                                </span>
                              )}
                              {row.model.supports_thinking && (
                                <Brain
                                  className="size-3 shrink-0 text-muted-foreground/75"
                                  aria-label={t("思考")}
                                />
                              )}
                              {row.isActive && (
                                <Check className="size-3.5 shrink-0 text-foreground" />
                              )}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  ))
                )}
              </div>
            </div>
          </div>

          {/* Collapsible Custom Model ID Input (on-demand single row, zero outer scroll) */}
          {customExpanded && (
            <div className="flex shrink-0 items-center gap-1.5 border-t border-border/60 bg-secondary/25 px-3 py-2">
              <input
                ref={customInputRef}
                id="model-picker-custom"
                type="text"
                className="h-7 min-w-0 flex-1 rounded-md border border-border bg-card px-2 font-mono text-2xs text-foreground outline-none placeholder:text-muted-foreground focus:border-ring"
                placeholder={t("输入任意自定义模型 ID…")}
                value={customModel}
                onChange={(e) => setCustomModel(e.currentTarget.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    applyCustomModel();
                  }
                }}
              />
              <Button type="button" size="xs" variant="outline" onClick={applyCustomModel}>
                {t("应用")}
              </Button>
            </div>
          )}

          {/* Slim Fixed Non-Scrolling Footer */}
          <footer className="flex shrink-0 items-center justify-between gap-2 border-t border-border/60 bg-secondary/25 px-3 py-1.5 text-3xs text-muted-foreground">
            <button
              type="button"
              id="model-picker-custom-toggle"
              aria-expanded={customExpanded}
              className="inline-flex cursor-pointer items-center gap-1 text-3xs text-muted-foreground hover:text-foreground"
              onClick={() => setCustomExpanded((prev) => !prev)}
            >
              <ChevronRight
                className={cn(
                  "size-3 transition-transform duration-150",
                  customExpanded && "rotate-90",
                )}
              />
              <span>{t("自定义模型 ID…")}</span>
            </button>

            <div className="flex shrink-0 items-center gap-2.5">
              {status && (
                <span className="font-mono text-3xs text-muted-foreground tabular-nums">
                  {formatUsd(status.budget.total_cost_usd)}
                </span>
              )}
              {onOpenSettings && (
                <button
                  type="button"
                  id="model-picker-settings-btn"
                  title={t("配置双档默认模型")}
                  className="inline-flex cursor-pointer items-center gap-1 text-3xs font-medium text-muted-foreground hover:text-foreground"
                  onClick={() => {
                    setModelOpen(false);
                    onOpenSettings();
                  }}
                >
                  <Settings className="size-3" />
                  <span>{t("设置")}</span>
                </button>
              )}
            </div>
          </footer>
        </PopoverPopup>
      </Popover>

      {/* Trigger B: Independent Thinking Level Dropdown (auto-hidden when unsupported) */}
      {thinkingState && (
        <Popover
          open={thinkingOpen}
          onOpenChange={(nextOpen) => {
            if (nextOpen) setModelOpen(false);
            setThinkingOpen(nextOpen);
          }}
        >
          <PopoverTrigger
            render={
              <Button
                type="button"
                id="zeus-thinking-pill"
                variant="ghost"
                size="compact"
                className="gap-1 rounded-md px-1.5 text-xs font-normal text-muted-foreground hover:bg-accent hover:text-foreground motion-safe:active:scale-[0.97]"
                aria-expanded={thinkingOpen}
                aria-haspopup="menu"
                title={t("切换思考档位")}
              />
            }
          >
            <span className="truncate">{thinkingState.effectiveLabel}</span>
          </PopoverTrigger>

          <PopoverPopup
            id="zeus-thinking-popover"
            align="start"
            side="top"
            sideOffset={8}
            role="menu"
            aria-label={t("思考档位")}
            className="w-[152px] overflow-hidden p-1"
          >
            <div className="px-2 py-1 text-3xs font-medium text-muted-foreground">
              {t("思考档位")}
            </div>
            <button
              type="button"
              role="menuitemradio"
              aria-checked={!thinkingState.currentLevel}
              data-thinking-level="default"
              className={cn(
                "flex h-8 w-full cursor-pointer items-center justify-between gap-2 rounded-md px-2 text-left text-xs",
                !thinkingState.currentLevel
                  ? "bg-accent font-medium text-foreground"
                  : "text-foreground hover:bg-accent/70",
              )}
              onClick={() => void selectThinking(null)}
            >
              <span className="truncate">
                {thinkingState.option.default
                  ? `${t("默认")} (${formatThinkingLevelLabel(thinkingState.option.default, "")})`
                  : t("默认")}
              </span>
              {!thinkingState.currentLevel && (
                <Check className="size-3.5 shrink-0 text-foreground" />
              )}
            </button>
            {(thinkingState.option.values ?? []).map((lvl) => {
              const isSelected = thinkingState.currentLevel === lvl;
              return (
                <button
                  key={lvl}
                  type="button"
                  role="menuitemradio"
                  aria-checked={isSelected}
                  data-thinking-level={lvl}
                  className={cn(
                    "flex h-8 w-full cursor-pointer items-center justify-between gap-2 rounded-md px-2 text-left text-xs",
                    isSelected
                      ? "bg-accent font-medium text-foreground"
                      : "text-foreground hover:bg-accent/70",
                  )}
                  onClick={() => void selectThinking(lvl)}
                >
                  <span className="truncate">
                    {formatThinkingLevelLabel(lvl, t("默认"))}
                  </span>
                  {isSelected && <Check className="size-3.5 shrink-0 text-foreground" />}
                </button>
              );
            })}
          </PopoverPopup>
        </Popover>
      )}
    </div>
  );
}

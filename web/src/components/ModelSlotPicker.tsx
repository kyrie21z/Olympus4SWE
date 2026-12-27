/*
 * Linked Provider/Driver -> Searchable Model List -> Reasoning/Thinking Level Picker
 * Adapted to Ariadne Warm Editorial Stone tokens for dual-tier role model selection.
 */
import {
  AlertCircle,
  Brain,
  Check,
  ChevronRight,
  Cpu,
  Search,
  Server,
  Sparkles,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import type {
  ModelCatalogItem,
  ModelOptionSpec,
  ModelSlotConfig,
  ProviderStatus,
} from "../api/types";
import { useT } from "../i18n";
import { cn } from "../lib/cn";
import { UiBadge } from "./ui/badge";
import { Button } from "./ui/button";
import { StatusDot } from "./ui/status-dot";

export function formatModelSlotSummary(
  slot: ModelSlotConfig | null | undefined,
  autoLabel: string,
): string {
  if (!slot || slot.kind === "auto" || !slot.provider) {
    return autoLabel;
  }
  const parts = [slot.provider];
  if (slot.model) {
    parts.push(slot.model);
  }
  if (slot.thinking_level) {
    parts.push(slot.thinking_level);
  }
  return parts.join(" · ");
}

export function formatDriverSpecFromSlot(slot: ModelSlotConfig | null | undefined): string | null {
  if (!slot || slot.kind !== "driver" || !slot.provider) return null;
  return slot.model ? `${slot.provider}@${slot.model}` : slot.provider;
}

export interface ModelSlotPickerProps {
  slotKey: "primary" | "worker";
  value: ModelSlotConfig;
  catalog: ProviderStatus[];
  disabled?: boolean;
  onChange: (next: ModelSlotConfig) => void;
}

interface GroupedModels {
  prefix: string | null;
  items: ModelCatalogItem[];
}

function groupModelsByPrefix(models: ModelCatalogItem[]): GroupedModels[] {
  const map = new Map<string, ModelCatalogItem[]>();
  for (const item of models) {
    const key = item.provider_prefix?.trim() || "";
    const bucket = map.get(key);
    if (bucket) {
      bucket.push(item);
    } else {
      map.set(key, [item]);
    }
  }
  const groups: GroupedModels[] = [];
  for (const [key, items] of map.entries()) {
    groups.push({ prefix: key || null, items });
  }
  return groups;
}

export function ModelSlotPicker({
  slotKey,
  value,
  catalog,
  disabled = false,
  onChange,
}: ModelSlotPickerProps) {
  const t = useT();
  const [search, setSearch] = useState("");
  const [customDraft, setCustomDraft] = useState(value.model ?? "");

  useEffect(() => {
    setCustomDraft(value.model ?? "");
  }, [value.model, value.provider, value.kind]);

  const allowApiProviders = slotKey === "primary";

  const drivers = useMemo(
    () =>
      catalog
        .filter((entry) => entry.kind === "driver")
        .sort((a, b) => Number(Boolean(b.available)) - Number(Boolean(a.available))),
    [catalog],
  );

  const apiProviders = useMemo(
    () =>
      allowApiProviders
        ? catalog
            .filter((entry) => entry.kind !== "driver")
            .sort((a, b) => Number(Boolean(b.configured)) - Number(Boolean(a.configured)))
        : [],
    [allowApiProviders, catalog],
  );

  const selectedEntry = useMemo(() => {
    if (value.kind === "auto" || !value.provider) return null;
    return (
      catalog.find(
        (entry) =>
          entry.id === value.provider &&
          (entry.kind === value.kind || (value.kind === "api" && !entry.kind)),
      ) ?? null
    );
  }, [catalog, value.kind, value.provider]);

  const allModels = useMemo(() => selectedEntry?.models ?? [], [selectedEntry]);

  const filteredModels = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return allModels;
    return allModels.filter(
      (item) =>
        item.id.toLowerCase().includes(q) ||
        item.label.toLowerCase().includes(q) ||
        (item.provider_prefix ?? "").toLowerCase().includes(q),
    );
  }, [allModels, search]);

  const groupedModels = useMemo(() => groupModelsByPrefix(filteredModels), [filteredModels]);
  const showPrefixHeaders = groupedModels.length > 1 || Boolean(groupedModels[0]?.prefix);

  const activeModelObj = useMemo(() => {
    if (!value.model) return null;
    return allModels.find((m) => m.id === value.model) ?? null;
  }, [allModels, value.model]);

  const reasoningOption: ModelOptionSpec | null = useMemo(() => {
    const opts = activeModelObj?.options ?? [];
    if (opts.length > 0) return opts[0] ?? null;
    // If the user typed a custom model under a driver whose catalog models advertise an option,
    // keep the driver's option choices accessible.
    const fallback = allModels.find((m) => (m.options?.length ?? 0) > 0)?.options?.[0];
    if (value.kind === "driver" && value.model && fallback) {
      return fallback;
    }
    return null;
  }, [activeModelObj, allModels, value.kind, value.model]);

  function selectAuto() {
    setSearch("");
    onChange({
      kind: "auto",
      provider: null,
      model: null,
      thinking_level: null,
    });
  }

  function selectProviderEntry(entry: ProviderStatus) {
    if (allowApiProviders && entry.kind === "driver" && entry.supports_control_plane === false) {
      return;
    }
    setSearch("");
    const kind: "api" | "driver" = entry.kind === "driver" ? "driver" : "api";
    const firstModel = entry.models?.[0]?.id ?? (entry.default_model || null);
    const keepExistingModel =
      value.kind === kind && value.provider === entry.id ? value.model ?? firstModel : firstModel;
    const matched = entry.models?.find((m) => m.id === keepExistingModel);
    const supportedValues = matched?.options?.[0]?.values ?? [];
    const nextThinking =
      value.thinking_level && supportedValues.includes(value.thinking_level)
        ? value.thinking_level
        : null;
    onChange({
      kind,
      provider: entry.id,
      model: keepExistingModel,
      thinking_level: nextThinking,
    });
  }

  function selectModel(item: ModelCatalogItem) {
    if (!selectedEntry) return;
    const kind: "api" | "driver" = selectedEntry.kind === "driver" ? "driver" : "api";
    const supportedValues = item.options?.[0]?.values ?? [];
    const nextThinking =
      value.thinking_level && supportedValues.includes(value.thinking_level)
        ? value.thinking_level
        : null;
    onChange({
      kind,
      provider: selectedEntry.id,
      model: item.id,
      thinking_level: nextThinking,
    });
  }

  function selectThinkingLevel(level: string | null) {
    if (value.kind === "auto" || !value.provider) return;
    onChange({
      ...value,
      thinking_level: level,
    });
  }

  function applyCustomModel() {
    if (value.kind === "auto" || !value.provider) return;
    const trimmed = customDraft.trim();
    onChange({
      ...value,
      model: trimmed || null,
    });
  }

  return (
    <div
      className="flex flex-col gap-3.5"
      data-slot-picker={slotKey}
    >
      {/* Step 1: Provider / External Driver selector */}
      <div className="flex flex-col gap-2">
        <div className="flex items-center justify-between gap-2">
          <span className="text-3xs font-semibold uppercase tracking-wider text-muted-foreground">
            {allowApiProviders ? t("1. 选择驱动或提供方") : t("1. 选择外部编码驱动")}
          </span>
          <span className="font-mono text-3xs text-muted-foreground">
            {drivers.filter((d) => d.available).length} {t("驱动可用")}
            {allowApiProviders
              ? ` · ${apiProviders.filter((p) => p.configured).length} ${t("API 已配置")}`
              : ""}
          </span>
        </div>

        <div className="flex flex-wrap gap-1.5">
          {/* Auto chip */}
          <button
            type="button"
            disabled={disabled}
            data-slot-provider={`${slotKey}:auto`}
            className={cn(
              "inline-flex h-8 cursor-pointer items-center gap-1.5 rounded-lg border px-2.5 text-xs font-medium transition-all disabled:cursor-not-allowed disabled:opacity-60",
              value.kind === "auto"
                ? "border-primary bg-primary/[0.08] text-foreground ring-1 ring-primary/40"
                : "border-border bg-background text-muted-foreground hover:border-input hover:bg-accent/60 hover:text-foreground",
            )}
            onClick={selectAuto}
          >
            <Sparkles className="size-3 text-primary" />
            <span>{t("自动选择")}</span>
            {value.kind === "auto" && <Check className="size-3 text-primary" />}
          </button>

          {/* External Coding Drivers */}
          {drivers.map((entry) => {
            const active = value.kind === "driver" && value.provider === entry.id;
            const modelCount = entry.models?.length ?? 0;
            const isAvailable = Boolean(entry.available);
            const isWorkerOnlyBlocked =
              allowApiProviders && entry.supports_control_plane === false;
            return (
              <button
                key={`driver:${entry.id}`}
                type="button"
                disabled={disabled || isWorkerOnlyBlocked}
                data-slot-provider={`${slotKey}:driver:${entry.id}`}
                title={
                  isWorkerOnlyBlocked
                    ? t(
                        "该驱动暂不支持主控只读/禁工具隔离，请在「执行模型（Worker）」槽位中使用。",
                      )
                    : entry.error || `${entry.label || entry.id} (${modelCount} models)`
                }
                className={cn(
                  "inline-flex h-8 cursor-pointer items-center gap-1.5 rounded-lg border px-2.5 text-xs font-medium transition-all disabled:cursor-not-allowed disabled:opacity-60",
                  active
                    ? "border-primary bg-primary/[0.08] text-foreground ring-1 ring-primary/40"
                    : isAvailable
                      ? "border-border bg-background text-foreground hover:border-input hover:bg-accent/60"
                      : "border-border/60 bg-background/50 text-muted-foreground opacity-70 hover:opacity-100",
                )}
                onClick={() => selectProviderEntry(entry)}
              >
                <StatusDot tone={isAvailable ? "ok" : "muted"} className="size-1.5" />
                <Server className="size-3 opacity-70" />
                <span className="font-mono">{entry.label || entry.id}</span>
                {isAvailable && modelCount > 0 && (
                  <span className="rounded bg-secondary px-1 py-0.5 font-mono text-3xs text-muted-foreground tabular-nums">
                    {modelCount}
                  </span>
                )}
                {isWorkerOnlyBlocked && (
                  <UiBadge size="sm" variant="muted">
                    {t("仅 Worker")}
                  </UiBadge>
                )}
                {!isAvailable && (
                  <span className="text-3xs text-muted-foreground">{t("未安装")}</span>
                )}
                {active && <Check className="size-3 text-primary" />}
              </button>
            );
          })}

          {/* API Providers */}
          {apiProviders.map((entry) => {
            const active = value.kind === "api" && value.provider === entry.id;
            const configured = Boolean(entry.configured);
            return (
              <button
                key={`api:${entry.id}`}
                type="button"
                disabled={disabled}
                data-slot-provider={`${slotKey}:api:${entry.id}`}
                className={cn(
                  "inline-flex h-8 cursor-pointer items-center gap-1.5 rounded-lg border px-2.5 text-xs font-medium transition-all disabled:cursor-not-allowed disabled:opacity-60",
                  active
                    ? "border-primary bg-primary/[0.08] text-foreground ring-1 ring-primary/40"
                    : configured
                      ? "border-border bg-background text-foreground hover:border-input hover:bg-accent/60"
                      : "border-border/60 bg-background/45 text-muted-foreground opacity-65 hover:opacity-100",
                )}
                onClick={() => selectProviderEntry(entry)}
              >
                <StatusDot tone={configured ? "ok" : "muted"} className="size-1.5" />
                <Cpu className="size-3 opacity-70" />
                <span className="font-mono">{entry.label || entry.id}</span>
                <UiBadge size="sm" variant={configured ? "success" : "muted"}>
                  {configured ? t("API") : t("未配置")}
                </UiBadge>
                {active && <Check className="size-3 text-primary" />}
              </button>
            );
          })}
        </div>
      </div>

      {/* Step 2: Searchable Model List for selected provider/driver */}
      {value.kind === "auto" ? (
        <div className="rounded-xl border border-dashed border-border/80 bg-background/50 px-3.5 py-2.5 text-xs text-muted-foreground">
          {allowApiProviders
            ? t(
                "当前跟随服务端环境变量与默认可用外部驱动自动路由；点击上方任意驱动（如 pi / opencode / codebuddy / codex / zcode）或已配置 API 提供方以锁定具体模型。",
              )
            : t(
                "编码 Worker 严格通过外部驱动执行；自动模式将按环境选择可用驱动并复用已配置 API 提供方，或直接点击上方外部驱动（如 pi / opencode / codebuddy / codex / zcode / antigravity）锁定具体模型。",
              )}
        </div>
      ) : (
        <div className="flex flex-col gap-2.5 rounded-xl border border-border/80 bg-background/70 p-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-3xs font-semibold uppercase tracking-wider text-muted-foreground">
              {t("2. 选择模型")} ·{" "}
              <span className="font-mono text-foreground">
                {selectedEntry?.label || value.provider}
              </span>
            </span>
            {allModels.length > 4 && (
              <div className="relative min-w-[180px] flex-1 sm:max-w-[240px]">
                <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
                <input
                  type="search"
                  data-slot-search={slotKey}
                  className="h-7 w-full rounded-lg border border-border bg-background pr-2 pl-7 text-xs text-foreground outline-none placeholder:text-muted-foreground focus:border-ring focus:ring-2 focus:ring-ring/20"
                  placeholder={t("搜索模型或前缀…")}
                  value={search}
                  onChange={(e) => setSearch(e.currentTarget.value)}
                />
              </div>
            )}
          </div>

          {selectedEntry?.error && (
            <div className="flex items-center gap-2 rounded-lg border border-border bg-secondary/50 px-2.5 py-2 text-xs text-muted-foreground">
              <AlertCircle className="size-3.5 shrink-0 text-primary" />
              <span className="truncate font-mono text-2xs">{selectedEntry.error}</span>
            </div>
          )}

          {filteredModels.length > 0 ? (
            <div
              className="flex max-h-[210px] flex-col gap-2 overflow-y-auto pr-0.5"
              data-slot-model-list={slotKey}
            >
              {groupedModels.map((group) => (
                <div key={group.prefix ?? "_root"} className="flex flex-col gap-1">
                  {showPrefixHeaders && group.prefix && (
                    <div className="px-1.5 pt-0.5 font-mono text-3xs font-semibold uppercase tracking-wider text-muted-foreground">
                      {group.prefix}
                    </div>
                  )}
                  <div className="grid grid-cols-1 gap-1 sm:grid-cols-2">
                    {group.items.map((item) => {
                      const isSelected = value.model === item.id;
                      return (
                        <button
                          key={item.id}
                          type="button"
                          disabled={disabled}
                          data-slot-model={`${slotKey}:${item.id}`}
                          className={cn(
                            "flex cursor-pointer items-center justify-between gap-2 rounded-lg border px-2.5 py-1.5 text-left transition-all disabled:cursor-not-allowed disabled:opacity-60",
                            isSelected
                              ? "border-primary bg-primary/[0.08] text-foreground ring-1 ring-primary/35"
                              : "border-border/70 bg-card text-foreground hover:border-input hover:bg-accent/55",
                          )}
                          onClick={() => selectModel(item)}
                        >
                          <div className="flex min-w-0 flex-col">
                            <span className="truncate font-mono text-xs font-medium">
                              {item.label}
                            </span>
                            {(item.context_window || item.supports_thinking) && (
                              <span className="flex items-center gap-1.5 text-3xs text-muted-foreground">
                                {item.context_window && (
                                  <span className="font-mono tabular-nums">
                                    {item.context_window}
                                  </span>
                                )}
                                {item.supports_thinking && (
                                  <span className="inline-flex items-center gap-0.5 text-primary/90">
                                    <Brain className="size-2.5" />
                                    {t("思考")}
                                  </span>
                                )}
                              </span>
                            )}
                          </div>
                          {isSelected && <Check className="size-3.5 shrink-0 text-primary" />}
                        </button>
                      );
                    })}
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <div className="rounded-lg border border-dashed border-border/70 px-3 py-2 text-xs text-muted-foreground">
              {allModels.length > 0
                ? t("没有匹配的模型，请调整关键词或在下方展开自定义模型 ID。")
                : t("该驱动暂未上报内置模型列表，可在下方展开自定义模型 ID 或保持驱动默认。")}
            </div>
          )}

          {/* Step 3: Reasoning / Thinking Level Selector (when model supports options) */}
          {reasoningOption && reasoningOption.values && reasoningOption.values.length > 0 && (
            <div
              className="flex flex-col gap-1.5 border-t border-border/70 pt-2.5"
              data-slot-thinking-group={slotKey}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="inline-flex items-center gap-1 text-3xs font-semibold uppercase tracking-wider text-muted-foreground">
                  <Brain className="size-3 text-primary" />
                  <span>
                    {t("3. 思考档位")} ({reasoningOption.id})
                  </span>
                </span>
                <span className="font-mono text-3xs text-muted-foreground">
                  {value.thinking_level || t("默认")}
                </span>
              </div>
              <div className="flex flex-wrap gap-1.5">
                <button
                  type="button"
                  disabled={disabled}
                  data-slot-thinking={`${slotKey}:default`}
                  className={cn(
                    "inline-flex h-7 cursor-pointer items-center rounded-md border px-2 font-mono text-2xs transition-all",
                    !value.thinking_level
                      ? "border-primary bg-primary/[0.08] font-semibold text-foreground ring-1 ring-primary/35"
                      : "border-border bg-card text-muted-foreground hover:text-foreground",
                  )}
                  onClick={() => selectThinkingLevel(null)}
                >
                  {t("默认")}
                </button>
                {reasoningOption.values.map((lvl) => {
                  const active = value.thinking_level === lvl;
                  return (
                    <button
                      key={lvl}
                      type="button"
                      disabled={disabled}
                      data-slot-thinking={`${slotKey}:${lvl}`}
                      className={cn(
                        "inline-flex h-7 cursor-pointer items-center rounded-md border px-2 font-mono text-2xs transition-all",
                        active
                          ? "border-primary bg-primary/[0.08] font-semibold text-foreground ring-1 ring-primary/35"
                          : "border-border bg-card text-muted-foreground hover:text-foreground",
                      )}
                      onClick={() => selectThinkingLevel(lvl)}
                    >
                      {lvl}
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          {/* Collapsed Advanced Fallback: Custom Model ID */}
          <details className="group border-t border-border/60 pt-2">
            <summary className="flex cursor-pointer list-none items-center gap-1 text-2xs font-medium text-muted-foreground hover:text-foreground">
              <ChevronRight className="size-3 transition-transform group-open:rotate-90" />
              <span>{t("高级：自定义模型 ID（兜底覆盖）")}</span>
            </summary>
            <div className="mt-2 flex items-center gap-2">
              <input
                type="text"
                data-slot-custom-model={slotKey}
                className="h-8 flex-1 rounded-lg border border-border bg-background px-2.5 font-mono text-xs text-foreground outline-none placeholder:text-muted-foreground focus:border-ring focus:ring-2 focus:ring-ring/20"
                placeholder={
                  selectedEntry?.default_model
                    ? `${t("默认")}: ${selectedEntry.default_model}`
                    : t("输入任意自定义模型 ID…")
                }
                value={customDraft}
                onChange={(e) => setCustomDraft(e.currentTarget.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") applyCustomModel();
                }}
              />
              <Button
                type="button"
                variant="outline"
                size="xs"
                disabled={disabled}
                onClick={applyCustomModel}
              >
                {t("应用")}
              </Button>
            </div>
          </details>
        </div>
      )}
    </div>
  );
}

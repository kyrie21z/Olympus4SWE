/*
 * Pure domain helpers for the T3 Code style Composer Model & Thinking Switcher.
 * Keeps provider readiness partitioning, sub-provider grouping, cross-engine search,
 * thinking-level resolution, and keyboard navigation cleanly testable without DOM mocks.
 */
import type {
  ModelCatalogItem,
  ModelOptionSpec,
  ModelSlotConfig,
  ProviderStatus,
} from "../api/types";

export interface ProviderPartition {
  ready: ProviderStatus[];
  unavailable: ProviderStatus[];
}

export interface ModelListRow {
  key: string;
  provider: ProviderStatus;
  model: ModelCatalogItem;
  isWorkerOnly: boolean;
  isActive: boolean;
}

export interface ModelGroupSection {
  key: string;
  label: string | null;
  providerId?: string;
  rows: ModelListRow[];
}

export interface ActiveThinkingState {
  model: ModelCatalogItem;
  option: ModelOptionSpec;
  currentLevel: string | null;
  effectiveLabel: string;
}

export interface TriggerDisplayState {
  providerId: string;
  label: string;
  isAuto: boolean;
  isHealthy: boolean;
}

export function isProviderReady(entry: ProviderStatus): boolean {
  return entry.kind === "driver" ? Boolean(entry.available) : Boolean(entry.configured);
}

/**
 * Splits catalog entries into ready vs unavailable while preserving drivers-before-API order.
 */
export function partitionProviders(catalog: readonly ProviderStatus[]): ProviderPartition {
  const drivers = catalog.filter((item) => item.kind === "driver");
  const apiProviders = catalog.filter((item) => item.kind !== "driver");
  const ordered = [...drivers, ...apiProviders];
  const ready: ProviderStatus[] = [];
  const unavailable: ProviderStatus[] = [];
  for (const entry of ordered) {
    if (isProviderReady(entry)) {
      ready.push(entry);
    } else {
      unavailable.push(entry);
    }
  }
  return { ready, unavailable };
}

export function resolveActiveProvider(params: {
  catalog: readonly ProviderStatus[];
  selectedGroupId: string | null;
  defaultProvider: string | null;
  primarySlot: ModelSlotConfig | null;
}): ProviderStatus | null {
  const { catalog, selectedGroupId, defaultProvider, primarySlot } = params;
  const { ready, unavailable } = partitionProviders(catalog);
  const primaryProvider =
    primarySlot && primarySlot.kind !== "auto" ? (primarySlot.provider ?? null) : null;
  const candidateId =
    selectedGroupId ??
    defaultProvider ??
    primaryProvider ??
    ready[0]?.id ??
    unavailable[0]?.id ??
    null;
  if (!candidateId) return null;
  return catalog.find((item) => item.id === candidateId) ?? ready[0] ?? unavailable[0] ?? null;
}

function isModelActive(params: {
  entry: ProviderStatus;
  model: ModelCatalogItem;
  defaultProvider: string | null;
  defaultModel: string | null;
  primarySlot: ModelSlotConfig | null;
  workerSlot: ModelSlotConfig | null;
}): boolean {
  const { entry, model, defaultProvider, defaultModel, primarySlot, workerSlot } = params;
  const isWorkerOnly = entry.kind === "driver" && entry.supports_control_plane === false;
  if (isWorkerOnly) {
    return workerSlot?.provider === entry.id && workerSlot?.model === model.id;
  }
  return (
    (defaultProvider === entry.id && defaultModel === model.id) ||
    (primarySlot?.provider === entry.id && primarySlot?.model === model.id)
  );
}

/**
 * Builds model sections for the single-scroll right pane:
 * - Empty query: groups the selected provider's models once by `provider_prefix`.
 * - Non-empty query: searches across all providers (ready first) and groups matches by provider.
 */
export function buildModelSections(params: {
  catalog: readonly ProviderStatus[];
  activeEntry: ProviderStatus | null;
  query: string;
  defaultProvider: string | null;
  defaultModel: string | null;
  primarySlot: ModelSlotConfig | null;
  workerSlot: ModelSlotConfig | null;
}): ModelGroupSection[] {
  const { catalog, activeEntry, query, defaultProvider, defaultModel, primarySlot, workerSlot } =
    params;
  const q = query.trim().toLowerCase();

  if (q) {
    const { ready, unavailable } = partitionProviders(catalog);
    const searchPool = [...ready, ...unavailable];
    const sections: ModelGroupSection[] = [];
    for (const entry of searchPool) {
      const models = entry.models ?? [];
      if (models.length === 0) continue;
      const entryText = `${entry.id} ${entry.label ?? ""}`.toLowerCase();
      const matched = models.filter((model) => {
        const prefix = (model.provider_prefix ?? "").toLowerCase();
        return (
          model.id.toLowerCase().includes(q) ||
          model.label.toLowerCase().includes(q) ||
          prefix.includes(q) ||
          entryText.includes(q)
        );
      });
      if (matched.length === 0) continue;
      const isWorkerOnly = entry.kind === "driver" && entry.supports_control_plane === false;
      sections.push({
        key: `search:${entry.kind}:${entry.id}`,
        label: entry.label || entry.id,
        providerId: entry.id,
        rows: matched.map((model) => ({
          key: `${entry.id}::${model.id}`,
          provider: entry,
          model,
          isWorkerOnly,
          isActive: isModelActive({
            entry,
            model,
            defaultProvider,
            defaultModel,
            primarySlot,
            workerSlot,
          }),
        })),
      });
    }
    return sections;
  }

  if (!activeEntry) return [];
  const models = activeEntry.models ?? [];
  if (models.length === 0) return [];

  const isWorkerOnly = activeEntry.kind === "driver" && activeEntry.supports_control_plane === false;
  const grouped = new Map<string, ModelCatalogItem[]>();
  for (const model of models) {
    const prefix = model.provider_prefix?.trim() || "";
    const bucket = grouped.get(prefix);
    if (bucket) {
      bucket.push(model);
    } else {
      grouped.set(prefix, [model]);
    }
  }

  const sections: ModelGroupSection[] = [];
  for (const [prefix, items] of grouped.entries()) {
    sections.push({
      key: `group:${activeEntry.id}:${prefix || "__default__"}`,
      label: prefix || null,
      providerId: activeEntry.id,
      rows: items.map((model) => ({
        key: `${activeEntry.id}::${model.id}`,
        provider: activeEntry,
        model,
        isWorkerOnly,
        isActive: isModelActive({
          entry: activeEntry,
          model,
          defaultProvider,
          defaultModel,
          primarySlot,
          workerSlot,
        }),
      })),
    });
  }
  return sections;
}

export function flattenModelRows(sections: readonly ModelGroupSection[]): ModelListRow[] {
  const flat: ModelListRow[] = [];
  for (const section of sections) {
    for (const row of section.rows) {
      flat.push(row);
    }
  }
  return flat;
}

const THINKING_OPTION_RE = /(think|reason|effort|thought)/i;

export function findThinkingOption(model: ModelCatalogItem | null | undefined): ModelOptionSpec | null {
  const options = model?.options;
  if (!options || options.length === 0) return null;
  const matched =
    options.find((opt) => THINKING_OPTION_RE.test(opt.id) && (opt.values?.length ?? 0) > 0) ??
    options.find((opt) => (opt.values?.length ?? 0) > 0) ??
    null;
  return matched && matched.values && matched.values.length > 0 ? matched : null;
}

const THINKING_LABEL_MAP: Record<string, string> = {
  off: "Off",
  none: "Off",
  minimal: "Minimal",
  low: "Low",
  medium: "Medium",
  med: "Medium",
  high: "High",
  xhigh: "XHigh",
  max: "Max",
};

export function formatThinkingLevelLabel(
  level: string | null | undefined,
  defaultLabel: string,
): string {
  const raw = (level ?? "").trim();
  if (!raw) return defaultLabel;
  const known = THINKING_LABEL_MAP[raw.toLowerCase()];
  if (known) return known;
  return raw.charAt(0).toUpperCase() + raw.slice(1);
}

export function resolveActiveThinkingState(params: {
  catalog: readonly ProviderStatus[];
  primarySlot: ModelSlotConfig | null;
  defaultProvider: string | null;
  defaultModel: string | null;
  defaultLabel: string;
}): ActiveThinkingState | null {
  const { catalog, primarySlot, defaultProvider, defaultModel, defaultLabel } = params;
  let providerId: string | null = null;
  let modelId: string | null = null;
  let currentLevel: string | null = null;

  if (defaultModel && defaultModel !== primarySlot?.model) {
    providerId = defaultProvider ?? primarySlot?.provider ?? null;
    modelId = defaultModel;
  } else if (primarySlot && primarySlot.kind !== "auto" && primarySlot.provider && primarySlot.model) {
    providerId = primarySlot.provider;
    modelId = primarySlot.model;
    currentLevel = primarySlot.thinking_level ?? null;
  } else if (defaultProvider && defaultModel) {
    providerId = defaultProvider;
    modelId = defaultModel;
  }

  if (!providerId || !modelId) return null;
  const entry = catalog.find((c) => c.id === providerId);
  const model = entry?.models?.find((m) => m.id === modelId) ?? null;
  const option = findThinkingOption(model);
  if (!model || !option) return null;

  const displayLevel = currentLevel || option.default || null;
  return {
    model,
    option,
    currentLevel,
    effectiveLabel: formatThinkingLevelLabel(displayLevel, defaultLabel),
  };
}

export function resolveTriggerDisplay(params: {
  catalog: readonly ProviderStatus[];
  primarySlot: ModelSlotConfig | null;
  defaultProvider: string | null;
  defaultModel: string | null;
  primaryDriver: string | null;
  autoLabel: string;
  autoShortLabel: string;
  fallbackLabel: string;
}): TriggerDisplayState {
  const {
    catalog,
    primarySlot,
    defaultProvider,
    defaultModel,
    primaryDriver,
    autoLabel,
    autoShortLabel,
    fallbackLabel,
  } = params;
  const { ready } = partitionProviders(catalog);
  const hasHealthy = ready.length > 0 || Boolean(primaryDriver);

  if (defaultModel) {
    const providerId = defaultProvider ?? primarySlot?.provider ?? "auto";
    const matched = catalog
      .find((c) => c.id === providerId)
      ?.models?.find((m) => m.id === defaultModel);
    return {
      providerId,
      label: matched?.label || defaultModel,
      isAuto: false,
      isHealthy: hasHealthy,
    };
  }

  if (primarySlot && primarySlot.kind !== "auto" && primarySlot.provider) {
    const entry = catalog.find((c) => c.id === primarySlot.provider);
    const matched = primarySlot.model
      ? entry?.models?.find((m) => m.id === primarySlot.model)
      : null;
    return {
      providerId: primarySlot.provider,
      label: matched?.label || primarySlot.model || entry?.label || primarySlot.provider,
      isAuto: false,
      isHealthy: entry ? isProviderReady(entry) : hasHealthy,
    };
  }

  if (defaultProvider) {
    const entry = catalog.find((c) => c.id === defaultProvider);
    return {
      providerId: defaultProvider,
      label: entry?.default_model || entry?.label || defaultProvider,
      isAuto: false,
      isHealthy: entry ? isProviderReady(entry) : hasHealthy,
    };
  }

  const activeApi = ready.find((item) => item.kind !== "driver");
  if (activeApi?.default_model) {
    return {
      providerId: "auto",
      label: `${autoShortLabel} · ${activeApi.default_model}`,
      isAuto: true,
      isHealthy: true,
    };
  }

  if (primaryDriver) {
    return {
      providerId: "auto",
      label: `${autoShortLabel} · ${primaryDriver}`,
      isAuto: true,
      isHealthy: true,
    };
  }

  return {
    providerId: "auto",
    label: hasHealthy ? autoLabel : fallbackLabel,
    isAuto: true,
    isHealthy: hasHealthy,
  };
}

export function stepHighlightIndex(current: number, delta: number, total: number): number {
  if (total <= 0) return -1;
  if (current < 0 || current >= total) {
    return delta >= 0 ? 0 : total - 1;
  }
  return (current + delta + total) % total;
}

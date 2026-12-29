import assert from "node:assert/strict";
import test from "node:test";

import type { ProviderStatus } from "../src/api/types.ts";
import {
  buildModelSections,
  flattenModelRows,
  formatThinkingLevelLabel,
  partitionProviders,
  resolveActiveProvider,
  resolveActiveThinkingState,
  resolveTriggerDisplay,
  stepHighlightIndex,
} from "../src/lib/modelSwitcher.ts";

const MOCK_CATALOG: ProviderStatus[] = [
  {
    id: "antigravity",
    label: "Antigravity",
    kind: "driver",
    available: true,
    configured: true,
    default_model: "gemini-4-neon",
    dialect: "",
    supports_control_plane: true,
    models: [
      {
        id: "gemini-4-neon",
        label: "gemini-4-neon",
        provider_prefix: "google-ai-ultra",
        context_window: "1.0M",
        supports_thinking: true,
        options: [
          {
            id: "thought_level",
            label: "Thinking",
            values: ["low", "medium", "high", "xhigh"],
            default: "high",
          },
        ],
      },
      {
        id: "gemini-4-carbon",
        label: "gemini-4-carbon",
        provider_prefix: "google-ai-ultra",
        context_window: "1.0M",
        supports_thinking: true,
        options: [
          {
            id: "thought_level",
            label: "Thinking",
            values: ["low", "medium", "high"],
            default: "medium",
          },
        ],
      },
    ],
  },
  {
    id: "pi",
    label: "Pi",
    kind: "driver",
    available: true,
    configured: true,
    default_model: "gemini-4-neon",
    dialect: "",
    supports_control_plane: true,
    models: [
      {
        id: "gemini-4-neon",
        label: "gemini-4-neon",
        provider_prefix: "google-ai-ultra",
        context_window: "1.0M",
        supports_thinking: true,
        options: [],
      },
      {
        id: "gpt-5.4-mini",
        label: "gpt-5.4-mini",
        provider_prefix: "openai",
        context_window: "400K",
        supports_thinking: false,
        options: [],
      },
    ],
  },
  {
    id: "codex",
    label: "Codex",
    kind: "driver",
    available: false,
    configured: false,
    default_model: "",
    dialect: "",
    supports_control_plane: true,
    models: [],
  },
  {
    id: "openai",
    label: "OpenAI",
    kind: "api",
    available: false,
    configured: false,
    default_model: "gpt-5",
    dialect: "openai",
    models: [
      {
        id: "gpt-5",
        label: "gpt-5",
        provider_prefix: null,
        context_window: "400K",
        supports_thinking: false,
        options: [],
      },
    ],
  },
];

test("partitionProviders separates ready and unavailable engines with drivers first", () => {
  const { ready, unavailable } = partitionProviders(MOCK_CATALOG);
  assert.deepEqual(
    ready.map((p) => p.id),
    ["antigravity", "pi"],
  );
  assert.deepEqual(
    unavailable.map((p) => p.id),
    ["codex", "openai"],
  );
});

test("buildModelSections groups once by provider_prefix without duplicating prefix per row", () => {
  const activeEntry = resolveActiveProvider({
    catalog: MOCK_CATALOG,
    selectedGroupId: "pi",
    defaultProvider: null,
    primarySlot: null,
  });
  assert.equal(activeEntry?.id, "pi");

  const sections = buildModelSections({
    catalog: MOCK_CATALOG,
    activeEntry,
    query: "",
    defaultProvider: null,
    defaultModel: null,
    primarySlot: { kind: "driver", provider: "pi", model: "gpt-5.4-mini", thinking_level: null },
    workerSlot: null,
  });

  assert.equal(sections.length, 2);
  assert.equal(sections[0]?.label, "google-ai-ultra");
  assert.equal(sections[1]?.label, "openai");
  assert.equal(sections[1]?.rows[0]?.isActive, true);
});

test("buildModelSections searches across all providers and attaches provider per row", () => {
  const sections = buildModelSections({
    catalog: MOCK_CATALOG,
    activeEntry: MOCK_CATALOG[0] ?? null,
    query: "gemini-4-neon",
    defaultProvider: null,
    defaultModel: null,
    primarySlot: null,
    workerSlot: null,
  });

  const rows = flattenModelRows(sections);
  assert.equal(sections.length, 2);
  assert.deepEqual(
    rows.map((r) => `${r.provider.id}:${r.model.id}`),
    ["antigravity:gemini-4-neon", "pi:gemini-4-neon"],
  );
});

test("resolveActiveThinkingState surfaces options for supported models and hides for unsupported", () => {
  const supported = resolveActiveThinkingState({
    catalog: MOCK_CATALOG,
    primarySlot: {
      kind: "driver",
      provider: "antigravity",
      model: "gemini-4-neon",
      thinking_level: "xhigh",
    },
    defaultProvider: null,
    defaultModel: null,
    defaultLabel: "默认",
  });
  assert.ok(supported);
  assert.equal(supported.effectiveLabel, "XHigh");
  assert.deepEqual(supported.option.values, ["low", "medium", "high", "xhigh"]);

  const defaultHint = resolveActiveThinkingState({
    catalog: MOCK_CATALOG,
    primarySlot: {
      kind: "driver",
      provider: "antigravity",
      model: "gemini-4-neon",
      thinking_level: null,
    },
    defaultProvider: null,
    defaultModel: null,
    defaultLabel: "默认",
  });
  assert.equal(defaultHint?.effectiveLabel, "High");

  const unsupported = resolveActiveThinkingState({
    catalog: MOCK_CATALOG,
    primarySlot: {
      kind: "driver",
      provider: "pi",
      model: "gpt-5.4-mini",
      thinking_level: null,
    },
    defaultProvider: null,
    defaultModel: null,
    defaultLabel: "默认",
  });
  assert.equal(unsupported, null);
});

test("resolveTriggerDisplay returns providerId for icon + compact model label without thinking duplication", () => {
  const pinned = resolveTriggerDisplay({
    catalog: MOCK_CATALOG,
    primarySlot: {
      kind: "driver",
      provider: "antigravity",
      model: "gemini-4-neon",
      thinking_level: "high",
    },
    defaultProvider: null,
    defaultModel: null,
    primaryDriver: "antigravity",
    autoLabel: "自动选择",
    autoShortLabel: "自动",
    fallbackLabel: "切换模型",
  });
  assert.equal(pinned.providerId, "antigravity");
  assert.equal(pinned.label, "gemini-4-neon");
  assert.equal(pinned.isAuto, false);

  const custom = resolveTriggerDisplay({
    catalog: MOCK_CATALOG,
    primarySlot: null,
    defaultProvider: null,
    defaultModel: "custom-gold-model",
    primaryDriver: "pi",
    autoLabel: "自动选择",
    autoShortLabel: "自动",
    fallbackLabel: "切换模型",
  });
  assert.equal(custom.label, "custom-gold-model");
});

test("formatThinkingLevelLabel and stepHighlightIndex handle edge cases cleanly", () => {
  assert.equal(formatThinkingLevelLabel("xhigh", "默认"), "XHigh");
  assert.equal(formatThinkingLevelLabel("medium", "默认"), "Medium");
  assert.equal(formatThinkingLevelLabel(null, "默认"), "默认");

  assert.equal(stepHighlightIndex(-1, 1, 5), 0);
  assert.equal(stepHighlightIndex(-1, -1, 5), 4);
  assert.equal(stepHighlightIndex(4, 1, 5), 0);
  assert.equal(stepHighlightIndex(0, -1, 5), 4);
  assert.equal(stepHighlightIndex(0, 1, 0), -1);
});

export type ProviderIconKind =
  | "auto"
  | "antigravity"
  | "pi"
  | "opencode"
  | "codebuddy"
  | "zcode"
  | "codex"
  | "openai"
  | "anthropic"
  | "claude"
  | "bailian"
  | "qwen"
  | "qoder"
  | "gemini"
  | "unknown";

export type ProviderIconRenderMode = "asset" | "inline-svg" | "lucide";

export interface ProviderIconSpec {
  readonly kind: ProviderIconKind;
  readonly mode: ProviderIconRenderMode;
  readonly assetFile?: string;
  readonly source: string;
  readonly license: string;
}

export const PROVIDER_ICON_SPECS: Readonly<Record<ProviderIconKind, ProviderIconSpec>> = {
  auto: {
    kind: "auto",
    mode: "lucide",
    source: "lucide-react (Sparkles)",
    license: "ISC",
  },
  antigravity: {
    kind: "antigravity",
    mode: "asset",
    assetFile: "antigravity.svg",
    source: "@lobehub/icons-static-svg (antigravity-color.svg)",
    license: "MIT",
  },
  pi: {
    kind: "pi",
    mode: "inline-svg",
    source: "pingdotgg/t3code (pi-light.svg) & agentclientprotocol/registry (pi-acp/icon.svg)",
    license: "MIT",
  },
  opencode: {
    kind: "opencode",
    mode: "inline-svg",
    source: "pingdotgg/t3code (opencode-light.svg) & agentclientprotocol/registry (opencode/icon.svg)",
    license: "MIT",
  },
  codebuddy: {
    kind: "codebuddy",
    mode: "asset",
    assetFile: "codebuddy.svg",
    source: "@lobehub/icons-static-svg (codebuddy-color.svg)",
    license: "MIT",
  },
  bailian: {
    kind: "bailian",
    mode: "asset",
    assetFile: "bailian.svg",
    source: "@lobehub/icons-static-svg (bailian-color.svg)",
    license: "MIT",
  },
  qwen: {
    kind: "qwen",
    mode: "inline-svg",
    source: "@lobehub/icons-static-svg (qwen.svg)",
    license: "MIT",
  },
  codex: {
    kind: "codex",
    mode: "inline-svg",
    source: "@lobehub/icons-static-svg (codex.svg)",
    license: "MIT",
  },
  openai: {
    kind: "openai",
    mode: "inline-svg",
    source: "pingdotgg/t3code (Icons.tsx OpenAI / codex-light.svg)",
    license: "MIT",
  },
  anthropic: {
    kind: "anthropic",
    mode: "inline-svg",
    source: "pingdotgg/t3code (Icons.tsx AnthropicIcon) & @lobehub/icons-static-svg (anthropic.svg)",
    license: "MIT",
  },
  claude: {
    kind: "claude",
    mode: "asset",
    assetFile: "claude.svg",
    source: "@lobehub/icons-static-svg (claude-color.svg) & pingdotgg/t3code (ClaudeAI)",
    license: "MIT",
  },
  qoder: {
    kind: "qoder",
    mode: "inline-svg",
    source: "agentclientprotocol/registry (qoder/icon.svg)",
    license: "Apache-2.0",
  },
  zcode: {
    kind: "zcode",
    mode: "inline-svg",
    source: "agentclientprotocol/registry (glm-acp-agent/icon.svg) & @lobehub/icons-static-svg (zai.svg) for Z.ai ZCode",
    license: "MIT",
  },
  gemini: {
    kind: "gemini",
    mode: "asset",
    assetFile: "gemini.svg",
    source: "@lobehub/icons-static-svg (gemini-color.svg)",
    license: "MIT",
  },
  unknown: {
    kind: "unknown",
    mode: "lucide",
    source: "lucide-react (Cpu)",
    license: "ISC",
  },
};

export function normalizeProviderId(id?: string | null): ProviderIconKind {
  const raw = (id ?? "").trim().toLowerCase();
  if (!raw || raw === "auto") return "auto";
  if (raw.includes("antigravity") || raw === "agy") return "antigravity";
  if (raw === "pi" || raw.startsWith("pi-") || raw.startsWith("pi:")) return "pi";
  if (raw.includes("opencode")) return "opencode";
  if (raw.includes("codebuddy")) return "codebuddy";
  if (
    raw.includes("zcode") ||
    raw.includes("zhipu") ||
    raw.includes("glm") ||
    raw === "zai" ||
    raw === "z.ai"
  ) {
    return "zcode";
  }
  if (raw.includes("codex")) return "codex";
  if (raw.includes("openai")) return "openai";
  if (raw.includes("claude")) return "claude";
  if (raw.includes("anthropic")) return "anthropic";
  if (raw.includes("bailian") || raw.includes("dashscope")) return "bailian";
  if (raw.includes("qwen")) return "qwen";
  if (raw.includes("qoder")) return "qoder";
  if (raw.includes("gemini")) return "gemini";
  return "unknown";
}

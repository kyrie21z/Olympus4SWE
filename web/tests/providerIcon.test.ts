import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  normalizeProviderId,
  PROVIDER_ICON_SPECS,
  type ProviderIconKind,
} from "../src/lib/providerIcons.ts";

const WEB_ROOT = fileURLToPath(new URL("..", import.meta.url));
const PROVIDERS_ASSETS_DIR = join(WEB_ROOT, "src", "assets", "providers");
const PROVIDER_ICON_TSX = join(WEB_ROOT, "src", "components", "ProviderIcon.tsx");

test("normalizeProviderId maps all canonical drivers, APIs, and aliases accurately", () => {
  const cases: Array<[string | null | undefined, ProviderIconKind]> = [
    [undefined, "auto"],
    [null, "auto"],
    ["", "auto"],
    ["  auto  ", "auto"],
    ["antigravity", "antigravity"],
    ["agy", "antigravity"],
    ["antigravity-acp", "antigravity"],
    ["pi", "pi"],
    ["pi-mono", "pi"],
    ["pi:google-ai-ultra", "pi"],
    ["opencode", "opencode"],
    ["codebuddy", "codebuddy"],
    ["codebuddy-code", "codebuddy"],
    ["zcode", "zcode"],
    ["zhipu", "zcode"],
    ["glm-acp-agent", "zcode"],
    ["zai", "zcode"],
    ["z.ai", "zcode"],
    ["codex", "codex"],
    ["openai-codex", "codex"],
    ["openai", "openai"],
    ["anthropic", "anthropic"],
    ["claude", "claude"],
    ["claude_code", "claude"],
    ["bailian", "bailian"],
    ["dashscope", "bailian"],
    ["qwen", "qwen"],
    ["qoder", "qoder"],
    ["gemini", "gemini"],
    ["custom-local-llm", "unknown"],
  ];

  for (const [input, expected] of cases) {
    assert.equal(normalizeProviderId(input), expected, `normalizeProviderId(${String(input)})`);
  }
});

test("bundled colored official SVG assets are local, valid, and safe for light & dark themes", () => {
  const assetSpecs = Object.values(PROVIDER_ICON_SPECS).filter((spec) => spec.mode === "asset");
  assert.ok(assetSpecs.length >= 5, "expected official color SVG assets");

  for (const spec of assetSpecs) {
    assert.ok(spec.assetFile, `${spec.kind} asset spec must declare assetFile`);
    const svgPath = join(PROVIDERS_ASSETS_DIR, spec.assetFile);
    const content = readFileSync(svgPath, "utf8");

    assert.match(content, /^<svg\b/, `${spec.assetFile} must start with <svg`);
    assert.match(content, /viewBox="[^"]+"/, `${spec.assetFile} must declare viewBox`);
    assert.ok(
      !content.toLowerCase().includes("<script"),
      `${spec.assetFile} must not contain script tags`,
    );
    assert.ok(
      !content.includes("currentColor"),
      `${spec.assetFile} is loaded via <img> and must not rely on currentColor (would turn black in dark mode)`,
    );
    const externalUrls = content.match(/https?:\/\/[^\s"']+/g) ?? [];
    for (const url of externalUrls) {
      assert.equal(
        url,
        "http://www.w3.org/2000/svg",
        `${spec.assetFile} must not reference external CDN URLs: ${url}`,
      );
    }
  }
});

test("ProviderIcon.tsx uses lucide-react for meta states and contains zero raw color literals", () => {
  const source = readFileSync(PROVIDER_ICON_TSX, "utf8");
  assert.match(source, /from "lucide-react"/, "auto/unknown icons must come from lucide-react");
  assert.match(source, /\bSparkles\b/, "auto icon must use lucide Sparkles");
  assert.match(source, /\bCpu\b/, "unknown fallback icon must use lucide Cpu");
  assert.equal(
    source.match(/(?<![&\w])#[0-9a-fA-F]{3,8}\b|\b(?:rgb|rgba|hsl|hsla|oklch)\(/g),
    null,
    "ProviderIcon.tsx must contain zero raw color literals",
  );

  for (const spec of Object.values(PROVIDER_ICON_SPECS)) {
    if (spec.mode === "asset" && spec.assetFile) {
      assert.ok(
        source.includes(`../assets/providers/${spec.assetFile}`),
        `ProviderIcon.tsx must import ${spec.assetFile}`,
      );
    }
  }
});

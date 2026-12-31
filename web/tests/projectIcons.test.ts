import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  deterministicProjectIconColor,
  extractProjectInitial,
  MAX_PROJECT_ICON_BYTES,
  PROJECT_ICON_COLORS,
  PROJECT_ICON_PRESET_NAMES,
  projectIconSwatchVar,
  projectIconToneVars,
  validateProjectIconFile,
} from "../src/lib/projectIcons.ts";

describe("projectIcons domain helpers", () => {
  it("deterministically maps slugs to the 8 semantic palette colors", () => {
    const colorA = deterministicProjectIconColor("olympus4swe");
    const colorA2 = deterministicProjectIconColor("OLYMPUS4SWE");
    assert.equal(colorA, colorA2);
    assert.ok(PROJECT_ICON_COLORS.includes(colorA));

    const distinct = new Set(
      [
        "olympus4swe",
        "blacknote-v2",
        "hermes-live",
        "shipreid-2400",
        "rgslpr",
        "alpha-api",
        "beta-web",
        "gamma-cli",
        "delta-ml",
        "epsilon-db",
      ].map((slug) => deterministicProjectIconColor(slug)),
    );
    assert.ok(distinct.size >= 4, `expected diverse default colors, got ${distinct.size}`);
  });

  it("extracts uppercase Latin or CJK initials cleanly", () => {
    assert.equal(extractProjectInitial("blacknote", "blacknote"), "B");
    assert.equal(extractProjectInitial("  hermes-core", "hermes"), "H");
    assert.equal(extractProjectInitial("黑笔记", "blacknote"), "黑");
    assert.equal(extractProjectInitial("   ", "olympus"), "O");
  });

  it("exposes CSS variable references without raw color literals", () => {
    for (const color of PROJECT_ICON_COLORS) {
      const vars = projectIconToneVars(color);
      assert.equal(vars.backgroundColor, `var(--proj-icon-${color}-bg)`);
      assert.equal(vars.color, `var(--proj-icon-${color}-fg)`);
      assert.equal(projectIconSwatchVar(color), `var(--proj-icon-${color}-swatch)`);
    }
    assert.equal(PROJECT_ICON_PRESET_NAMES.length, 18);
  });

  it("validates upload size and extension limits", () => {
    assert.equal(validateProjectIconFile({ name: "logo.svg", size: 1200 }), null);
    assert.equal(validateProjectIconFile({ name: "avatar.PNG", size: 4096 }), null);
    assert.equal(validateProjectIconFile({ name: "photo.webp", size: MAX_PROJECT_ICON_BYTES }), null);
    assert.equal(validateProjectIconFile({ name: "empty.png", size: 0 }), "empty");
    assert.equal(
      validateProjectIconFile({ name: "huge.png", size: MAX_PROJECT_ICON_BYTES + 1 }),
      "too_large",
    );
    assert.equal(validateProjectIconFile({ name: "script.html", size: 128 }), "unsupported_type");
  });
});

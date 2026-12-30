import assert from "node:assert/strict";
import test from "node:test";

import {
  countMediaOnlyParagraphImages,
  safeImageSrc,
  safeUrlTransform,
} from "../src/lib/markdownMedia.ts";

test("safeImageSrc allows same-origin verification artifact relative paths and URL-encoded names", () => {
  const rel =
    "/api/projects/blacknote-v2/verification-artifacts/receipts/run_abc123/artifacts/final%20overview.png";
  assert.equal(safeImageSrc(rel), rel);
  assert.equal(safeUrlTransform(rel), rel);

  const httpsUrl = "https://example.com/screenshots/verify.webp";
  assert.equal(safeImageSrc(httpsUrl), httpsUrl);
});

test("safeImageSrc rejects unsafe schemes, mailto, and protocol-relative bypasses", () => {
  assert.equal(safeImageSrc("javascript:alert(1)"), "");
  assert.equal(safeImageSrc("java\tscript:alert(1)"), "");
  assert.equal(safeImageSrc("data:image/svg+xml,<svg/>"), "");
  assert.equal(safeImageSrc("mailto:test@example.com"), "");
  assert.equal(safeImageSrc("//evil.example.com/leak.png"), "");
  assert.equal(safeImageSrc("/\\evil.example.com/leak.png"), "");
  assert.equal(safeImageSrc("\\evil.example.com\\leak.png"), "");
  assert.equal(safeImageSrc("   "), "");
  assert.equal(safeImageSrc(undefined), "");
});

test("countMediaOnlyParagraphImages detects single and multi-image galleries without mixing prose", () => {
  assert.equal(
    countMediaOnlyParagraphImages({
      type: "element",
      tagName: "p",
      children: [{ type: "element", tagName: "img" }],
    }),
    1,
  );
  assert.equal(
    countMediaOnlyParagraphImages({
      type: "element",
      tagName: "p",
      children: [
        { type: "element", tagName: "img" },
        { type: "text", value: "\n" },
        { type: "element", tagName: "br" },
        { type: "element", tagName: "img" },
      ],
    }),
    2,
  );
  assert.equal(
    countMediaOnlyParagraphImages({
      type: "element",
      tagName: "p",
      children: [
        { type: "text", value: "Caption: " },
        { type: "element", tagName: "img" },
      ],
    }),
    0,
  );
  assert.equal(countMediaOnlyParagraphImages(undefined), 0);
});

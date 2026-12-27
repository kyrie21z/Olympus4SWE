import assert from "node:assert/strict";
import test from "node:test";

import {
  copyTextToClipboard,
  extractClipboardImageFiles,
  type ClipboardDataLike,
} from "../src/lib/clipboard.ts";

function makeFakeFile(
  bytes: number[],
  name: string,
  type: string,
  lastModified: number,
): File {
  return new File([new Uint8Array(bytes)], name, { type, lastModified });
}

test("dedupes screenshot present in both clipboardData.items and clipboardData.files with different lastModified and name", () => {
  const fromItems = makeFakeFile([137, 80, 78, 71], "image.png", "image/png", 1700000000100);
  const fromFiles = makeFakeFile([137, 80, 78, 71], "screenshot-2026.png", "image/png", 1700000000255);

  const data: ClipboardDataLike = {
    items: [
      {
        kind: "file",
        type: "image/png",
        getAsFile: () => fromItems,
      },
    ],
    files: [fromFiles],
  };

  const result = extractClipboardImageFiles(data);
  assert.equal(result.files.length, 1);
  assert.equal(result.files[0], fromItems);
  assert.equal(result.hadUnsupportedImage, false);
  assert.equal(result.readFailed, false);
});

test("keeps multiple distinct images pasted together inside data.items without duplicating from data.files", () => {
  const first = makeFakeFile([1, 2, 3], "a.png", "image/png", 100);
  const second = makeFakeFile([4, 5, 6, 7], "b.webp", "image/webp", 200);
  const dupFirst = makeFakeFile([1, 2, 3], "clipboard-1.png", "image/png", 999);

  const data: ClipboardDataLike = {
    items: [
      { kind: "string", type: "text/plain", getAsFile: () => null },
      { kind: "file", type: "image/png", getAsFile: () => first },
      { kind: "file", type: "image/webp", getAsFile: () => second },
    ],
    files: [dupFirst, second],
  };

  const result = extractClipboardImageFiles(data);
  assert.equal(result.files.length, 2);
  assert.deepEqual(
    result.files.map((f) => f.name),
    ["a.png", "b.webp"],
  );
});

test("does not fall back to data.files when data.items already carries an unsupported image file", () => {
  const svgFile = makeFakeFile([60, 115, 118, 103], "icon.svg", "image/svg+xml", 100);
  const fallbackPng = makeFakeFile([1, 2, 3], "fallback.png", "image/png", 101);

  const data: ClipboardDataLike = {
    items: [{ kind: "file", type: "image/svg+xml", getAsFile: () => svgFile }],
    files: [fallbackPng],
  };

  const result = extractClipboardImageFiles(data);
  assert.equal(result.files.length, 0);
  assert.equal(result.hadUnsupportedImage, true);
  assert.equal(result.readFailed, false);
});

test("falls back to data.files when data.items is missing or contains only non-file items", () => {
  const pngFile = makeFakeFile([1, 2, 3, 4], "clip.png", "image/png", 500);

  const missingItems = extractClipboardImageFiles({ files: [pngFile] });
  assert.equal(missingItems.files.length, 1);
  assert.equal(missingItems.files[0], pngFile);

  const stringOnlyItems = extractClipboardImageFiles({
    items: [{ kind: "string", type: "text/plain", getAsFile: () => null }],
    files: [pngFile],
  });
  assert.equal(stringOnlyItems.files.length, 1);
  assert.equal(stringOnlyItems.files[0], pngFile);
});

test("marks readFailed when an image item returns null from getAsFile", () => {
  const result = extractClipboardImageFiles({
    items: [{ kind: "file", type: "image/png", getAsFile: () => null }],
    files: [makeFakeFile([1, 2], "dup.png", "image/png", 123)],
  });
  assert.equal(result.files.length, 0);
  assert.equal(result.readFailed, true);
});

test("copyTextToClipboard falls back to execCommand when navigator.clipboard rejects", async () => {
  const origNavigator = globalThis.navigator;
  const origDocument = globalThis.document;
  let capturedValue = "";
  let removed = false;

  Object.defineProperty(globalThis, "navigator", {
    configurable: true,
    value: {
      clipboard: {
        writeText: async () => {
          throw new Error("NotAllowedError");
        },
      },
    },
  });
  Object.defineProperty(globalThis, "document", {
    configurable: true,
    value: {
      createElement: () => ({
        value: "",
        style: {},
        setAttribute() {},
        select() {},
      }),
      body: {
        appendChild(el: { value: string }) {
          capturedValue = el.value;
        },
        removeChild() {
          removed = true;
        },
      },
      execCommand(cmd: string) {
        return cmd === "copy";
      },
    },
  });

  try {
    const ok = await copyTextToClipboard('{"event_seq":42}');
    assert.equal(ok, true);
    assert.equal(capturedValue, '{"event_seq":42}');
    assert.equal(removed, true);
  } finally {
    Object.defineProperty(globalThis, "navigator", { configurable: true, value: origNavigator });
    Object.defineProperty(globalThis, "document", { configurable: true, value: origDocument });
  }
});

import assert from "node:assert/strict";
import test from "node:test";

import {
  isEditableKeyboardTarget,
  resolveEventNavDirection,
  resolveEventNavStep,
} from "../src/lib/eventKeyboardNav.ts";

test("isEditableKeyboardTarget detects inputs, selects, textareas, contenteditable, and roles", () => {
  assert.equal(isEditableKeyboardTarget({ tagName: "INPUT" }), true);
  assert.equal(isEditableKeyboardTarget({ tagName: "textarea" }), true);
  assert.equal(isEditableKeyboardTarget({ tagName: "SELECT" }), true);
  assert.equal(isEditableKeyboardTarget({ tagName: "DIV", isContentEditable: true }), true);
  assert.equal(
    isEditableKeyboardTarget({
      tagName: "DIV",
      getAttribute: (name) => (name === "role" ? "textbox" : null),
    }),
    true,
  );
  assert.equal(
    isEditableKeyboardTarget({
      tagName: "SPAN",
      closest: () => ({ tagName: "INPUT" }),
    }),
    true,
  );
  assert.equal(isEditableKeyboardTarget({ tagName: "BUTTON" }), false);
  assert.equal(isEditableKeyboardTarget({ tagName: "BODY" }), false);
  assert.equal(isEditableKeyboardTarget(null), false);
});

test("resolveEventNavDirection maps j/k and ArrowDown/ArrowUp while ignoring modifiers and inputs", () => {
  assert.equal(resolveEventNavDirection({ key: "j" }), "next");
  assert.equal(resolveEventNavDirection({ key: "ArrowDown" }), "next");
  assert.equal(resolveEventNavDirection({ key: "k" }), "prev");
  assert.equal(resolveEventNavDirection({ key: "ArrowUp" }), "prev");
  assert.equal(resolveEventNavDirection({ key: "j", ctrlKey: true }), null);
  assert.equal(resolveEventNavDirection({ key: "k", metaKey: true }), null);
  assert.equal(resolveEventNavDirection({ key: "j", altKey: true }), null);
  assert.equal(resolveEventNavDirection({ key: "ArrowDown", shiftKey: true }), null);
  assert.equal(resolveEventNavDirection({ key: "ArrowUp", shiftKey: true }), null);
  assert.equal(resolveEventNavDirection({ key: "j", shiftKey: true }), null);
  assert.equal(resolveEventNavDirection({ key: "j", isComposing: true }), null);
  assert.equal(resolveEventNavDirection({ key: "j", defaultPrevented: true }), null);
  assert.equal(resolveEventNavDirection({ key: "j", target: { tagName: "INPUT" } }), null);
  assert.equal(resolveEventNavDirection({ key: "x" }), null);
});

test("resolveEventNavStep advances within page, crosses page boundaries, and stops at ends", () => {
  // Starting from unselected
  assert.deepEqual(
    resolveEventNavStep({
      direction: "next",
      currentIndex: -1,
      pageItemCount: 12,
      currentPage: 0,
      totalPages: 2,
      pageSize: 12,
      totalItems: 15,
    }),
    { page: 0, indexInPage: 0 },
  );
  assert.deepEqual(
    resolveEventNavStep({
      direction: "prev",
      currentIndex: -1,
      pageItemCount: 12,
      currentPage: 0,
      totalPages: 2,
      pageSize: 12,
      totalItems: 15,
    }),
    { page: 0, indexInPage: 11 },
  );

  // Moving inside a page
  assert.deepEqual(
    resolveEventNavStep({
      direction: "next",
      currentIndex: 2,
      pageItemCount: 12,
      currentPage: 0,
      totalPages: 2,
      pageSize: 12,
      totalItems: 15,
    }),
    { page: 0, indexInPage: 3 },
  );

  // Crossing to next page
  assert.deepEqual(
    resolveEventNavStep({
      direction: "next",
      currentIndex: 11,
      pageItemCount: 12,
      currentPage: 0,
      totalPages: 2,
      pageSize: 12,
      totalItems: 15,
    }),
    { page: 1, indexInPage: 0 },
  );

  // Crossing back to previous page
  assert.deepEqual(
    resolveEventNavStep({
      direction: "prev",
      currentIndex: 0,
      pageItemCount: 3,
      currentPage: 1,
      totalPages: 2,
      pageSize: 12,
      totalItems: 15,
    }),
    { page: 0, indexInPage: 11 },
  );

  // Boundaries
  assert.equal(
    resolveEventNavStep({
      direction: "prev",
      currentIndex: 0,
      pageItemCount: 12,
      currentPage: 0,
      totalPages: 2,
      pageSize: 12,
      totalItems: 15,
    }),
    null,
  );
  assert.equal(
    resolveEventNavStep({
      direction: "next",
      currentIndex: 2,
      pageItemCount: 3,
      currentPage: 1,
      totalPages: 2,
      pageSize: 12,
      totalItems: 15,
    }),
    null,
  );
  assert.equal(
    resolveEventNavStep({
      direction: "next",
      currentIndex: -1,
      pageItemCount: 0,
      currentPage: 0,
      totalPages: 1,
      pageSize: 12,
      totalItems: 0,
    }),
    null,
  );
});

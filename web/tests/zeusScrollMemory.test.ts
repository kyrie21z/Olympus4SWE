import assert from "node:assert/strict";
import test from "node:test";

import {
  computeTimelineScrollState,
  createZeusScrollMemory,
  resolveRestoreScrollTarget,
  type StorageLike,
} from "../src/lib/zeusScrollMemory.ts";

function createMockStorage(initial: Record<string, string> = {}): StorageLike & {
  dump: () => Record<string, string>;
} {
  const store = new Map<string, string>(Object.entries(initial));
  return {
    getItem(key) {
      return store.get(key) ?? null;
    },
    setItem(key, value) {
      store.set(key, value);
    },
    removeItem(key) {
      store.delete(key);
    },
    dump() {
      return Object.fromEntries(store.entries());
    },
  };
}

test("computeTimelineScrollState detects mid-timeline overflow vs near-bottom", () => {
  const mid = computeTimelineScrollState({
    scrollTop: 420,
    scrollHeight: 2400,
    clientHeight: 600,
  });
  assert.deepEqual(mid, {
    scrollTop: 420,
    nearBottom: false,
    showScrollToEnd: true,
  });

  const bottom = computeTimelineScrollState({
    scrollTop: 1750,
    scrollHeight: 2400,
    clientHeight: 600,
  });
  assert.deepEqual(bottom, {
    scrollTop: 1750,
    nearBottom: true,
    showScrollToEnd: false,
  });

  const shortList = computeTimelineScrollState({
    scrollTop: 0,
    scrollHeight: 640,
    clientHeight: 600,
  });
  assert.deepEqual(shortList, {
    scrollTop: 0,
    nearBottom: true,
    showScrollToEnd: false,
  });
});

test("resolveRestoreScrollTarget restores saved mid-timeline position and clamps overflow", () => {
  const restored = resolveRestoreScrollTarget(
    { scrollTop: 520, nearBottom: false },
    { scrollHeight: 2400, clientHeight: 600 },
  );
  assert.deepEqual(restored, {
    targetScrollTop: 520,
    nearBottom: false,
    showScrollToEnd: true,
  });

  const clamped = resolveRestoreScrollTarget(
    { scrollTop: 5000, nearBottom: false },
    { scrollHeight: 1400, clientHeight: 600 },
  );
  assert.deepEqual(clamped, {
    targetScrollTop: 800,
    nearBottom: true,
    showScrollToEnd: false,
  });
});

test("resolveRestoreScrollTarget snaps instantaneously to bottom on first visit or nearBottom=true", () => {
  assert.deepEqual(
    resolveRestoreScrollTarget(null, { scrollHeight: 2400, clientHeight: 600 }),
    {
      targetScrollTop: 1800,
      nearBottom: true,
      showScrollToEnd: false,
    },
  );

  assert.deepEqual(
    resolveRestoreScrollTarget(
      { scrollTop: 1720, nearBottom: true },
      { scrollHeight: 2800, clientHeight: 600 },
    ),
    {
      targetScrollTop: 2200,
      nearBottom: true,
      showScrollToEnd: false,
    },
  );

  assert.deepEqual(
    resolveRestoreScrollTarget(
      { scrollTop: 0, nearBottom: false },
      { scrollHeight: 2400, clientHeight: 600 },
    ),
    {
      targetScrollTop: 1800,
      nearBottom: true,
      showScrollToEnd: false,
    },
  );
});

test("createZeusScrollMemory isolates chapters, enforces LRU cap, and rehydrates from sessionStorage", () => {
  const storage = createMockStorage();
  const memory = createZeusScrollMemory({ maxEntries: 2, storage });

  memory.write("ch-1", { scrollTop: 310, nearBottom: false });
  memory.write("ch-2", { scrollTop: 740, nearBottom: false });
  // Touch ch-1 so ch-2 becomes LRU
  assert.deepEqual(memory.read("ch-1"), { scrollTop: 310, nearBottom: false });

  memory.write("ch-3", { scrollTop: 1200, nearBottom: true });
  assert.equal(memory.size(), 2);
  assert.equal(memory.read("ch-2"), null);
  assert.deepEqual(memory.read("ch-1"), { scrollTop: 310, nearBottom: false });
  assert.deepEqual(memory.read("ch-3"), { scrollTop: 1200, nearBottom: true });

  // Simulate fresh module / page reload using the same sessionStorage backing
  const rehydrated = createZeusScrollMemory({ maxEntries: 2, storage });
  assert.deepEqual(rehydrated.read("ch-1"), { scrollTop: 310, nearBottom: false });
  assert.deepEqual(rehydrated.read("ch-3"), { scrollTop: 1200, nearBottom: true });
  assert.equal(rehydrated.read("ch-2"), null);
});

test("createZeusScrollMemory tolerates malformed storage and throwing storage safely", () => {
  const badStorage = createMockStorage({
    "olympus.zeus.scroll.v1": "{not-valid-json",
  });
  const recovered = createZeusScrollMemory({ storage: badStorage });
  assert.equal(recovered.read("ch-1"), null);
  recovered.write("ch-1", { scrollTop: 220, nearBottom: false });
  assert.deepEqual(recovered.read("ch-1"), { scrollTop: 220, nearBottom: false });

  const throwingStorage: StorageLike = {
    getItem() {
      throw new Error("denied");
    },
    setItem() {
      throw new Error("quota");
    },
    removeItem() {
      throw new Error("denied");
    },
  };
  const resilient = createZeusScrollMemory({ storage: throwingStorage });
  resilient.write("ch-9", { scrollTop: 450, nearBottom: false });
  assert.deepEqual(resilient.read("ch-9"), { scrollTop: 450, nearBottom: false });
  resilient.clear();
  assert.equal(resilient.read("ch-9"), null);
});

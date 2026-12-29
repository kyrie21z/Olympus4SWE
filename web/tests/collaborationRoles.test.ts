import assert from "node:assert/strict";
import test from "node:test";

import {
  CORE_ROLE_LABELS,
  RIGHT_COLUMN_ROLES,
  canonicalizeCollaborationRole,
  resolveOlympianMedallionKey,
} from "../src/lib/collaborationRoles.ts";

test("canonicalizeCollaborationRole maps legacy gods and fragmented workers into 5 canonical roles", () => {
  assert.equal(canonicalizeCollaborationRole("zeus"), "Zeus");
  assert.equal(canonicalizeCollaborationRole("intake"), "Zeus");

  for (const raw of [
    "council",
    "prometheus",
    "athena",
    "metis",
    "align",
    "design",
    "captain",
    "researcher",
    "logician",
    "critic",
    "contrarian",
    "explorer",
    "architect",
    "hermes_worker:explorer:wrk-exp-1",
    "craft:architect",
    "arena:explorer",
  ]) {
    assert.equal(canonicalizeCollaborationRole(raw), "Council", raw);
  }

  for (const raw of [
    "hermes",
    "chronos",
    "planner",
    "plan",
    "orchestrate",
    "orchestrator",
    "hermes_worker:ops:wrk-1",
    "craft:planner",
  ]) {
    assert.equal(canonicalizeCollaborationRole(raw), "Hermes", raw);
  }

  for (const raw of [
    "hephaestus",
    "hephaestus:T01",
    "hephaestus-2",
    "builder",
    "builder:T01",
    "builder:T02",
    "builder:T03",
    "worker:T03",
    "coder:T04",
    "hermes_worker:builder:wrk-1",
    "craft:builder",
    "craft:implementer",
    "arena:candidate_a",
    "hillclimb:optimizer",
  ]) {
    assert.equal(canonicalizeCollaborationRole(raw), "Hephaestus", raw);
  }

  for (const raw of [
    "argus",
    "hermes_verifier:round_1",
    "hermes_verifier:round_2",
    "verifier",
    "verifier:T01",
    "momus",
    "reviewer:T02",
    "auditor:T03",
    "hermes_worker:verifier:wrk-v1",
    "craft:reviewer",
    "arena:verifier",
    "hillclimb:auditor",
  ]) {
    assert.equal(canonicalizeCollaborationRole(raw), "Argus", raw);
  }

  assert.equal(canonicalizeCollaborationRole("human"), null);
  assert.equal(canonicalizeCollaborationRole(""), null);
});

test("canonical role metadata exposes strictly 5 roles with balanced left/right column placement", () => {
  assert.deepEqual(Object.keys(CORE_ROLE_LABELS).sort(), [
    "Argus",
    "Council",
    "Hephaestus",
    "Hermes",
    "Zeus",
  ]);
  assert.equal(RIGHT_COLUMN_ROLES.has("Hermes"), true);
  assert.equal(RIGHT_COLUMN_ROLES.has("Argus"), true);
  assert.equal(RIGHT_COLUMN_ROLES.has("Zeus"), false);
  assert.equal(RIGHT_COLUMN_ROLES.has("Council"), false);
  assert.equal(RIGHT_COLUMN_ROLES.has("Hephaestus"), false);
});

test("resolveOlympianMedallionKey maps core roles, council seats, and legacy aliases cleanly", () => {
  assert.equal(resolveOlympianMedallionKey("Zeus"), "zeus");
  assert.equal(resolveOlympianMedallionKey("Hermes"), "hermes");
  assert.equal(resolveOlympianMedallionKey("Hephaestus"), "hephaestus");
  assert.equal(resolveOlympianMedallionKey("Argus"), "argus");
  assert.equal(resolveOlympianMedallionKey("Council"), "council");

  assert.equal(resolveOlympianMedallionKey("builder:T01"), "hephaestus");
  assert.equal(resolveOlympianMedallionKey("verifier"), "argus");
  assert.equal(resolveOlympianMedallionKey("chronos"), "hermes");
  assert.equal(resolveOlympianMedallionKey("prometheus"), "council");
  assert.equal(resolveOlympianMedallionKey("athena"), "council");
  assert.equal(resolveOlympianMedallionKey("metis"), "council");
  assert.equal(resolveOlympianMedallionKey("researcher"), "researcher");
  assert.equal(resolveOlympianMedallionKey("logician"), "logician");
  assert.equal(resolveOlympianMedallionKey("contrarian"), "critic");
});

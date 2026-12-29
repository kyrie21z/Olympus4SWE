import assert from "node:assert/strict";
import test from "node:test";

import {
  INITIAL_PROJECT_RAIL_STATE,
  collapseProjectRailState,
  dismissProjectRailState,
  openProjectRailState,
  resolveRecallProjectSlug,
  toggleProjectRailFromTopbar,
} from "../src/lib/projectRailState.ts";

const SAMPLE_PROJECTS = [
  { slug: "olympus4swe", is_archived: false },
  { slug: "shipreid", is_archived: false },
  { slug: "legacy-repo", is_archived: true },
] as const;

test("collapseProjectRailState preserves activeSlug and lastSlug so topbar toggle cleanly re-expands", () => {
  const opened = openProjectRailState(INITIAL_PROJECT_RAIL_STATE, "olympus4swe", {
    source: "sidebar",
    autoPulled: false,
  });
  assert.equal(opened.activeSlug, "olympus4swe");
  assert.equal(opened.lastSlug, "olympus4swe");
  assert.equal(opened.expanded, true);

  const collapsed = collapseProjectRailState(opened);
  assert.equal(collapsed.activeSlug, "olympus4swe");
  assert.equal(collapsed.lastSlug, "olympus4swe");
  assert.equal(collapsed.expanded, false);

  const recalled = toggleProjectRailFromTopbar(collapsed, {
    messages: [],
    projects: SAMPLE_PROJECTS,
  });
  assert.equal(recalled.outcome, "expanded");
  assert.equal(recalled.targetSlug, "olympus4swe");
  assert.equal(recalled.state.activeSlug, "olympus4swe");
  assert.equal(recalled.state.expanded, true);
});

test("dismissProjectRailState clears floating capsule while keeping lastSlug recallable from topbar", () => {
  const opened = openProjectRailState(INITIAL_PROJECT_RAIL_STATE, "shipreid", {
    source: "message_badge",
    autoPulled: false,
  });
  const dismissed = dismissProjectRailState(opened);
  assert.equal(dismissed.activeSlug, null);
  assert.equal(dismissed.expanded, false);
  assert.equal(dismissed.lastSlug, "shipreid");

  const recalled = toggleProjectRailFromTopbar(dismissed, {
    messages: [{ project_slug: "olympus4swe" }],
    projects: SAMPLE_PROJECTS,
  });
  assert.equal(recalled.outcome, "opened");
  assert.equal(recalled.targetSlug, "shipreid");
  assert.equal(recalled.state.activeSlug, "shipreid");
  assert.equal(recalled.state.expanded, true);
  assert.equal(recalled.state.meta?.source, "topbar_toggle");
});

test("toggleProjectRailFromTopbar collapses when already open and stays symmetric on repeated clicks", () => {
  const firstOpen = toggleProjectRailFromTopbar(INITIAL_PROJECT_RAIL_STATE, {
    activeTurnProjectSlug: "shipreid",
    messages: [{ project_slug: "olympus4swe" }],
    projects: SAMPLE_PROJECTS,
  });
  assert.equal(firstOpen.outcome, "opened");
  assert.equal(firstOpen.targetSlug, "shipreid");
  assert.equal(firstOpen.state.expanded, true);

  const secondClose = toggleProjectRailFromTopbar(firstOpen.state, {
    activeTurnProjectSlug: "shipreid",
    messages: [{ project_slug: "olympus4swe" }],
    projects: SAMPLE_PROJECTS,
  });
  assert.equal(secondClose.outcome, "collapsed");
  assert.equal(secondClose.targetSlug, "shipreid");
  assert.equal(secondClose.state.expanded, false);
  assert.equal(secondClose.state.activeSlug, "shipreid");

  const thirdReopen = toggleProjectRailFromTopbar(secondClose.state, {
    activeTurnProjectSlug: "shipreid",
    messages: [{ project_slug: "olympus4swe" }],
    projects: SAMPLE_PROJECTS,
  });
  assert.equal(thirdReopen.outcome, "expanded");
  assert.equal(thirdReopen.state.expanded, true);
});

test("resolveRecallProjectSlug follows priority order and skips stale or archived defaults", () => {
  assert.equal(
    resolveRecallProjectSlug({
      currentRailSlug: null,
      lastRailSlug: "deleted-project",
      activeTurnProjectSlug: null,
      messages: [
        { project_slug: "olympus4swe" },
        { project_slug: "shipreid" },
      ],
      projects: SAMPLE_PROJECTS,
    }),
    "shipreid",
  );

  assert.equal(
    resolveRecallProjectSlug({
      currentRailSlug: null,
      lastRailSlug: null,
      activeTurnProjectSlug: null,
      messages: [],
      projects: [
        { slug: "archived-one", is_archived: true },
        { slug: "active-one", is_archived: false },
      ],
    }),
    "active-one",
  );

  assert.equal(
    resolveRecallProjectSlug({
      currentRailSlug: null,
      lastRailSlug: null,
      activeTurnProjectSlug: null,
      messages: [],
      projects: [],
    }),
    null,
  );
});

test("toggleProjectRailFromTopbar reports no_project cleanly when workspace has zero projects", () => {
  const result = toggleProjectRailFromTopbar(INITIAL_PROJECT_RAIL_STATE, {
    messages: [],
    projects: [],
  });
  assert.equal(result.outcome, "no_project");
  assert.equal(result.targetSlug, null);
  assert.deepEqual(result.state, INITIAL_PROJECT_RAIL_STATE);
});

test("autoPulled open collapses on new project but preserves expanded state on same project", () => {
  const autoOpened = openProjectRailState(INITIAL_PROJECT_RAIL_STATE, "shipreid", {
    source: "router",
    autoPulled: true,
  });
  assert.equal(autoOpened.expanded, false);

  const manualExpanded = toggleProjectRailFromTopbar(autoOpened, {
    messages: [],
    projects: SAMPLE_PROJECTS,
  }).state;
  assert.equal(manualExpanded.expanded, true);

  const sameProjectRefresh = openProjectRailState(manualExpanded, "shipreid", {
    source: "router",
    autoPulled: true,
  });
  assert.equal(sameProjectRefresh.expanded, true);

  const differentProjectAuto = openProjectRailState(manualExpanded, "olympus4swe", {
    source: "router",
    autoPulled: true,
  });
  assert.equal(differentProjectAuto.expanded, false);
  assert.equal(differentProjectAuto.activeSlug, "olympus4swe");
});

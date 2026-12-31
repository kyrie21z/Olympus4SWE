import assert from "node:assert/strict";
import test from "node:test";

import type {
  ProjectGitHubStatus,
  PullRequestChecksResponse,
  PullRequestSummary,
} from "../src/api/githubClient.ts";
import {
  EMPTY_INLINE_CONFIRM,
  INLINE_CONFIRM_TTL_MS,
  armInlineConfirm,
  evaluateMergeGuard,
  formatTopbarSegments,
  isInlineConfirmArmed,
  partitionChecksVisibility,
  requiresDefaultBranchConfirmation,
  resolvePrimaryFooterAction,
  resolveTriggerTone,
} from "../src/lib/githubPr.ts";

function makePr(overrides: Partial<PullRequestSummary> = {}): PullRequestSummary {
  return {
    number: 735,
    title: "feat(web): GitHub PR/CI popover",
    url: "https://github.com/kyrie21z/Olympus4SWE/pull/735",
    state: "open",
    is_draft: false,
    base_ref: "main",
    head_ref: "feat/github-pr-ci-integration",
    head_sha: "abc123",
    mergeable: "MERGEABLE",
    updated_at: "2026-12-31T08:00:00Z",
    checks_summary: {
      passed: 11,
      pending: 0,
      failed: 0,
      total: 11,
      state: "passed",
    },
    ...overrides,
  };
}

function makeStatus(overrides: Partial<ProjectGitHubStatus> = {}): ProjectGitHubStatus {
  return {
    project_slug: "olympus4swe",
    is_git_repo: true,
    branch: "feat/github-pr-ci-integration",
    default_branch: "main",
    is_default_branch: false,
    dirty_files_count: 0,
    ahead: 0,
    behind: 0,
    has_upstream: true,
    available: true,
    unavailable_reason: null,
    unavailable_message: null,
    repo: {
      owner: "kyrie21z",
      name: "Olympus4SWE",
      full_name: "kyrie21z/Olympus4SWE",
      url: "https://github.com/kyrie21z/Olympus4SWE",
      remote_name: "origin",
    },
    current_pr: makePr(),
    recent_open_prs: [makePr()],
    fetched_at: 1735632000,
    cached: false,
    ...overrides,
  };
}

test("requiresDefaultBranchConfirmation guards commit, push, and create_pr on default branch", () => {
  assert.equal(requiresDefaultBranchConfirmation("commit", true), true);
  assert.equal(requiresDefaultBranchConfirmation("push", true), true);
  assert.equal(requiresDefaultBranchConfirmation("create_pr", true), true);
  assert.equal(requiresDefaultBranchConfirmation("merge_pr", true), false);
  assert.equal(requiresDefaultBranchConfirmation("rerun_failed_checks", true), false);
  assert.equal(requiresDefaultBranchConfirmation("push", false), false);
});

test("evaluateMergeGuard hard-blocks draft and conflicting PRs, flags failed/pending CI", () => {
  const ready = evaluateMergeGuard(makePr());
  assert.equal(ready.allowed, true);
  assert.equal(ready.hardBlocked, false);
  assert.equal(ready.needsOverride, false);

  const draft = evaluateMergeGuard(makePr({ state: "draft", is_draft: true }));
  assert.equal(draft.allowed, false);
  assert.equal(draft.hardBlocked, true);

  const conflicting = evaluateMergeGuard(makePr({ mergeable: "CONFLICTING" }));
  assert.equal(conflicting.allowed, false);
  assert.equal(conflicting.hardBlocked, true);

  const failing = evaluateMergeGuard(
    makePr({
      checks_summary: { passed: 9, pending: 1, failed: 1, total: 11, state: "failed" },
    }),
  );
  assert.equal(failing.allowed, false);
  assert.equal(failing.hardBlocked, false);
  assert.equal(failing.needsOverride, true);
  assert.match(failing.reason ?? "", /CI 失败/);
});

test("formatTopbarSegments and resolveTriggerTone stay clean for local-only and PR states", () => {
  const greenStatus = makeStatus();
  const greenSeg = formatTopbarSegments(greenStatus);
  assert.equal(greenSeg.prNumberLabel, "#735");
  assert.equal(greenSeg.checksLabel, "CI 11/11");
  assert.equal(greenSeg.stateLabel, "可合并");
  assert.equal(resolveTriggerTone(greenStatus), "ok");

  const localOnly = makeStatus({
    available: false,
    unavailable_reason: "no_github_remote",
    current_pr: null,
    dirty_files_count: 3,
    ahead: 2,
    behind: 1,
  });
  const localSeg = formatTopbarSegments(localOnly);
  assert.equal(localSeg.dirtyLabel, "3 改动");
  assert.equal(localSeg.syncLabel, "↑2 ↓1");
  assert.equal(localSeg.prNumberLabel, null);
  assert.equal(resolveTriggerTone(localOnly), "warn");

  const failedPr = makeStatus({
    current_pr: makePr({
      checks_summary: { passed: 9, pending: 0, failed: 2, total: 11, state: "failed" },
    }),
  });
  assert.equal(formatTopbarSegments(failedPr).checksLabel, "CI 2 失败");
  assert.equal(resolveTriggerTone(failedPr), "bad");
});

test("partitionChecksVisibility collapses completed items by default and expands on toggle", () => {
  const payload: PullRequestChecksResponse = {
    project_slug: "olympus4swe",
    pr_number: 735,
    available: true,
    summary: { passed: 2, pending: 1, failed: 1, total: 4, state: "failed" },
    attention: [
      { name: "pytest", status: "completed", conclusion: "FAILURE", group: "attention", bucket: "fail" },
    ],
    running: [
      { name: "e2e", status: "in_progress", conclusion: null, group: "running", bucket: "pending" },
    ],
    completed: [
      { name: "ruff", status: "completed", conclusion: "SUCCESS", group: "completed", bucket: "pass" },
      { name: "mypy", status: "completed", conclusion: "SUCCESS", group: "completed", bucket: "pass" },
    ],
    fetched_at: 1735632000,
    cached: false,
  };

  const collapsed = partitionChecksVisibility(payload, false);
  assert.equal(collapsed.attention.length, 1);
  assert.equal(collapsed.running.length, 1);
  assert.equal(collapsed.visibleCompleted.length, 0);
  assert.equal(collapsed.hiddenCompletedCount, 2);
  assert.equal(collapsed.hasCompletedToggle, true);

  const expanded = partitionChecksVisibility(payload, true);
  assert.equal(expanded.visibleCompleted.length, 2);
  assert.equal(expanded.hiddenCompletedCount, 0);
});

test("resolvePrimaryFooterAction maintains single-CTA priority and inline confirm respects TTL", () => {
  assert.equal(resolvePrimaryFooterAction(makeStatus()), "merge_pr");
  assert.equal(
    resolvePrimaryFooterAction(
      makeStatus({
        current_pr: makePr({
          checks_summary: { passed: 10, pending: 0, failed: 1, total: 11, state: "failed" },
        }),
      }),
    ),
    "rerun_failed",
  );
  assert.equal(
    resolvePrimaryFooterAction(
      makeStatus({ current_pr: null, dirty_files_count: 2 }),
    ),
    "commit",
  );
  assert.equal(
    resolvePrimaryFooterAction(
      makeStatus({ current_pr: null, dirty_files_count: 0, ahead: 1 }),
    ),
    "create_pr",
  );

  // Switching activePr updates primary CTA to match the selected PR rather than status.current_pr
  const failingPr = makePr({
    number: 736,
    checks_summary: { passed: 10, pending: 0, failed: 1, total: 11, state: "failed" },
  });
  const greenPr = makePr({
    number: 732,
    checks_summary: { passed: 11, pending: 0, failed: 0, total: 11, state: "passed" },
  });
  const statusWithFailingCurrent = makeStatus({
    current_pr: failingPr,
    recent_open_prs: [failingPr, greenPr],
  });
  assert.equal(resolvePrimaryFooterAction(statusWithFailingCurrent, failingPr), "rerun_failed");
  assert.equal(resolvePrimaryFooterAction(statusWithFailingCurrent, greenPr), "merge_pr");

  // Default branch with no current_pr viewing an open mergeable PR from recent_open_prs
  const defaultBranchStatus = makeStatus({
    branch: "main",
    is_default_branch: true,
    current_pr: null,
    recent_open_prs: [greenPr],
  });
  assert.equal(resolvePrimaryFooterAction(defaultBranchStatus, greenPr), "merge_pr");

  assert.equal(isInlineConfirmArmed(EMPTY_INLINE_CONFIRM, "merge:735:squash", 1000), false);
  const armed = armInlineConfirm("merge:735:squash", 1000);
  assert.equal(isInlineConfirmArmed(armed, "merge:735:squash", 1000 + INLINE_CONFIRM_TTL_MS), true);
  assert.equal(isInlineConfirmArmed(armed, "merge:735:squash", 1001 + INLINE_CONFIRM_TTL_MS), false);
  assert.equal(isInlineConfirmArmed(armed, "push", 1500), false);
});

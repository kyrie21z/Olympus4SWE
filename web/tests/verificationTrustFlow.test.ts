import assert from "node:assert/strict";
import test from "node:test";

import type {
  EscalationView,
  VerificationReceiptView,
  ZeusDelegationView,
} from "../src/api/zeusClient.ts";
import type { RunProjection, RunSummary } from "../src/api/types.ts";
import {
  computeReceiptMetrics,
  computeUnifiedActiveCount,
  extractFirstScreenHighlights,
  extractReceiptCriteria,
  filterHermesWorkersForDelegation,
  findMatchingHermesOrchestratorRunIds,
  formatDualLayerPlanProgress,
  formatEvidenceBundleButtonLabel,
  groupVerificationItemsBySource,
  matchLatestReceiptForRunIds,
  mergeDelegationRunIds,
  partitionVerificationArtifacts,
  pickUnattachedProjectReceipts,
  planChapterReceiptOwnership,
  resolveEffectiveRunStatus,
  resolveHandoffDetailTarget,
  resolveHandoffExecutionViewModel,
  resolveVerdictPresentation,
  selectActiveProjectionForDelegation,
} from "../src/lib/verificationTrustFlow.ts";

function makeReceipt(
  overrides: Partial<VerificationReceiptView> = {},
): VerificationReceiptView {
  return {
    receipt_id: "rcpt-001",
    run_id: "run-001",
    project_slug: "demo-app",
    round_index: 1,
    max_rounds: 2,
    risk_tier: "standard",
    verdict: "pass",
    isolation_mode: "policy_plus_integrity",
    acceptance_total: 3,
    acceptance_passed: 3,
    acceptance_failed: 0,
    acceptance_unverified: 0,
    holdout_total: 2,
    holdout_passed: 2,
    holdout_failed: 0,
    blocking_count: 0,
    advisory_count: 0,
    unverified_count: 0,
    spec_sha256: "spec-sha-1234",
    holdout_manifest_sha256: "manifest-sha-5678",
    receipt_sha256: "receipt-sha-9999",
    summary: "All acceptance and holdout checks passed.",
    created_at: "2026-12-27T10:00:00Z",
    duration_ms: 4200,
    budget_ratio: 0.25,
    unverified_dependencies: [],
    items: [
      {
        item_id: "acc-1",
        source: "acceptance_spec",
        title: "Login form submits cleanly",
        status: "passed",
        evidence_summary: "POST /login returned 200",
        evidence_url: "/api/projects/demo-app/verification-artifacts/receipts/run-001/artifacts/round_1/login.png",
      },
      {
        item_id: "hold-1",
        source: "holdout",
        title: "Concurrent duplicate click guard",
        status: "passed",
        evidence_summary: "Second click rejected with 409",
      },
      {
        item_id: "exp-1",
        source: "exploratory",
        title: "Dark mode contrast sweep",
        status: "passed",
        evidence_summary: "No contrast violations",
      },
    ],
    blocking_findings: [],
    advisory_findings: [],
    screenshots: [
      {
        relpath: "receipts/run-001/artifacts/round_1/login.png",
        filename: "login.png",
        url: "/api/projects/demo-app/verification-artifacts/receipts/run-001/artifacts/round_1/login.png",
        media_type: "image/png",
        size_bytes: 2048,
        is_image: true,
      },
    ],
    artifacts: [
      {
        relpath: "receipts/run-001/artifacts/round_1/login.png",
        filename: "login.png",
        url: "/api/projects/demo-app/verification-artifacts/receipts/run-001/artifacts/round_1/login.png",
        media_type: "image/png",
        size_bytes: 2048,
        is_image: true,
      },
      {
        relpath: "receipts/run-001/artifacts/round_1/verifier.log",
        filename: "verifier.log",
        url: "/api/projects/demo-app/verification-artifacts/receipts/run-001/artifacts/round_1/verifier.log",
        media_type: "text/plain; charset=utf-8",
        size_bytes: 512,
        is_image: false,
      },
    ],
    ...overrides,
  };
}

test("resolveVerdictPresentation enforces zero false-green across all verdicts", () => {
  const cleanPass = resolveVerdictPresentation(makeReceipt({ verdict: "pass" }));
  assert.equal(cleanPass.kind, "pass");
  assert.equal(cleanPass.tone, "success");
  assert.equal(cleanPass.isGreenAllowed, true);

  const passWithAdvisories = resolveVerdictPresentation(
    makeReceipt({ verdict: "pass", advisory_count: 2 }),
  );
  assert.equal(passWithAdvisories.kind, "pass_with_advisories");
  assert.equal(passWithAdvisories.tone, "warning");
  assert.equal(passWithAdvisories.isGreenAllowed, false);

  const failVerdict = resolveVerdictPresentation(
    makeReceipt({ verdict: "fail", blocking_count: 1 }),
  );
  assert.equal(failVerdict.kind, "fail");
  assert.equal(failVerdict.tone, "error");
  assert.equal(failVerdict.isGreenAllowed, false);

  // Even if verdict says "pass", any blocking finding forces red fail
  const contradictoryPass = resolveVerdictPresentation(
    makeReceipt({ verdict: "pass", blocking_count: 1 }),
  );
  assert.equal(contradictoryPass.kind, "fail");
  assert.equal(contradictoryPass.tone, "error");
  assert.equal(contradictoryPass.isGreenAllowed, false);

  const unverifiedOnly = resolveVerdictPresentation(
    makeReceipt({
      verdict: "unverified_only",
      unverified_count: 2,
      unverified_dependencies: ["stripe-sandbox"],
    }),
  );
  assert.equal(unverifiedOnly.kind, "unverified_only");
  assert.equal(unverifiedOnly.tone, "error");
  assert.equal(unverifiedOnly.isGreenAllowed, false);

  const partial = resolveVerdictPresentation(
    makeReceipt({ verdict: "partial", unverified_count: 1 }),
  );
  assert.equal(partial.kind, "partial");
  assert.equal(partial.tone, "warning");
  assert.equal(partial.isGreenAllowed, false);
});

test("extractFirstScreenHighlights exposes blocking findings and unverified dependencies", () => {
  const receipt = makeReceipt({
    verdict: "fail",
    blocking_count: 1,
    unverified_count: 1,
    unverified_dependencies: ["postgres-live"],
    blocking_findings: [
      {
        finding_id: "f-1",
        severity: "blocking",
        title: "Checkout returns HTTP 500 on empty cart",
        description: "Submitting checkout with 0 items throws uncaught TypeError.",
        repro_steps: ["Open /checkout", "Click Pay"],
        remediation_hint: "Guard empty cart before tax calc.",
      },
    ],
    items: [
      {
        item_id: "acc-u1",
        source: "acceptance_spec",
        title: "External payment webhook verified",
        status: "unverified",
        external_dep_name: "stripe-sandbox",
        unverified_reason: "STRIPE_WEBHOOK_SECRET not configured in sandbox",
      },
    ],
  });

  const highlights = extractFirstScreenHighlights(receipt);
  assert.equal(highlights.length, 3);
  assert.equal(highlights[0]?.kind, "blocking");
  assert.match(highlights[0]?.title ?? "", /Checkout returns HTTP 500/);
  assert.equal(highlights[1]?.kind, "unverified");
  assert.equal(highlights[1]?.externalDepName, "stripe-sandbox");
  assert.match(highlights[1]?.reason ?? "", /STRIPE_WEBHOOK_SECRET/);
  assert.equal(highlights[2]?.externalDepName, "postgres-live");
});

test("computeReceiptMetrics, partitionVerificationArtifacts, and button label deduplicate artifacts", () => {
  const receipt = makeReceipt();
  const { screenshots, textArtifacts } = partitionVerificationArtifacts(receipt);
  assert.equal(screenshots.length, 1);
  assert.equal(textArtifacts.length, 1);

  const metrics = computeReceiptMetrics(receipt);
  assert.equal(metrics.acceptancePassed, 3);
  assert.equal(metrics.acceptanceTotal, 3);
  assert.equal(metrics.holdoutPassed, 2);
  assert.equal(metrics.holdoutTotal, 2);
  assert.equal(metrics.screenshotCount, 1);
  assert.equal(metrics.logArtifactCount, 1);

  const label = formatEvidenceBundleButtonLabel(receipt);
  assert.match(label, /3 条验货项/);
  assert.match(label, /1 张截图/);
});

test("groupVerificationItemsBySource preserves acceptance_spec -> holdout -> exploratory order", () => {
  const receipt = makeReceipt();
  const groups = groupVerificationItemsBySource(receipt.items ?? []);
  assert.deepEqual(
    groups.map((g) => g.source),
    ["acceptance_spec", "holdout", "exploratory"],
  );
  assert.equal(groups[0]?.passedCount, 1);
});

test("resolveHandoffExecutionViewModel tracks executing workers, verifying, and repairing phases", () => {
  const delegation: ZeusDelegationView = {
    delegation_id: "del-1",
    zeus_thread_id: "th-1",
    project_slug: "demo-app",
    kind: "project_hermes",
    objective: "Ship checkout",
    status: "running",
    dispatched_run_ids: ["run-001"],
    summary: "已冻结验货单，Hermes 正在编排实现",
    created_at: "2026-12-27T10:00:00Z",
    updated_at: "2026-12-27T10:01:00Z",
  };
  const escalation: EscalationView = {
    escalation_id: "esc-1",
    delegation_id: "del-1",
    zeus_thread_id: "th-1",
    run_id: "run-001",
    project_slug: "demo-app",
    scope: "user_inbox",
    category: "spec_ruling",
    status: "user_resolved",
    question_summary: "Confirm spec",
    ruling_payload: { post_approve_action: "handoff_hermes" },
    created_at: "2026-12-27T10:00:00Z",
    updated_at: "2026-12-27T10:00:30Z",
  };

  const baseProjection = {
    run_id: "run-001",
    status: "running",
    stage_pipeline: [],
    hermes_workers: [
      {
        worker_id: "w-1",
        role: "frontend",
        title: "Checkout UI",
        status: "running",
        step_count: 4,
        last_action: "Editing CartView.tsx",
        started_at: "2026-12-27T10:00:10Z",
        updated_at: "2026-12-27T10:00:40Z",
      },
      {
        worker_id: "w-2",
        role: "backend",
        title: "Payment API",
        status: "completed",
        step_count: 6,
        summary: "Added idempotency key check",
        started_at: "2026-12-27T10:00:05Z",
        finished_at: "2026-12-27T10:00:35Z",
      },
    ],
  } as unknown as RunProjection;

  const execVm = resolveHandoffExecutionViewModel({
    delegation,
    escalation,
    projection: baseProjection,
    nowMs: Date.parse("2026-12-27T10:01:10Z"),
  });
  assert.equal(execVm.isHermesFlow, true);
  assert.equal(execVm.phase, "executing");
  assert.equal(execVm.totalWorkers, 2);
  assert.equal(execVm.runningWorkers, 1);
  assert.equal(execVm.completedWorkers, 1);
  assert.match(execVm.subcopy, /独立验货员真跑验收并出具证据包/);

  const verifyVm = resolveHandoffExecutionViewModel({
    delegation,
    escalation,
    projection: {
      ...baseProjection,
      post_dag: { status: "verifying", total_rounds: 1, rounds: [] },
    } as unknown as RunProjection,
  });
  assert.equal(verifyVm.phase, "verifying");
  assert.match(verifyVm.headline, /独立验货员实机验货中/);

  const repairVm = resolveHandoffExecutionViewModel({
    delegation,
    escalation,
    projection: {
      ...baseProjection,
      post_dag: {
        status: "repairing",
        total_rounds: 2,
        rounds: [
          { sequence: 1, reported_round: 0, event_seq: 1, created_at: "2026-12-27T10:01:00Z", phase: "recheck", outcome: "failed", summary: "" },
          { sequence: 2, reported_round: 1, event_seq: 2, created_at: "2026-12-27T10:01:10Z", phase: "repair", outcome: "completed", summary: "" },
        ],
      },
    } as unknown as RunProjection,
  });
  assert.equal(repairVm.phase, "repairing");
  assert.match(repairVm.headline, /第 1\/2 轮定向修复/);
});

test("matchLatestReceiptForRunIds and pickUnattachedProjectReceipts deduplicate receipts cleanly", () => {
  const r1 = makeReceipt({ receipt_id: "rcpt-2", run_id: "run-001", round_index: 2 });
  const r2 = makeReceipt({ receipt_id: "rcpt-1", run_id: "run-001", round_index: 1 });
  const r3 = makeReceipt({ receipt_id: "rcpt-3", run_id: "run-002", round_index: 1 });
  const list = [r1, r2, r3];

  const matched = matchLatestReceiptForRunIds(list, ["run-001"]);
  assert.equal(matched?.receipt_id, "rcpt-2");

  const unattached = pickUnattachedProjectReceipts(list, new Set(["rcpt-2"]));
  assert.deepEqual(
    unattached.map((r) => r.receipt_id),
    ["rcpt-3"],
  );
});

test("selectActiveProjectionForDelegation prefers active run_impl over completed Stage-1 run_align", () => {
  const alignCompleted = {
    run_id: "run-align-1",
    status: "completed",
    stage_pipeline: [],
    hermes_workers: [],
  } as unknown as RunProjection;
  const implRunning = {
    run_id: "run-impl-2",
    status: "running",
    stage_pipeline: [],
    hermes_workers: [
      {
        worker_id: "w-1",
        role: "builder",
        title: "Implement feature",
        status: "running",
        step_count: 2,
        last_action: "Editing app.tsx",
      },
    ],
  } as unknown as RunProjection;

  const selected = selectActiveProjectionForDelegation(
    ["run-align-1", "run-impl-2"],
    "run-align-1",
    { "run-align-1": alignCompleted, "run-impl-2": implRunning },
  );
  assert.equal(selected?.run_id, "run-impl-2");

  // Even before run_impl is persisted, an actively running delegation must not flip to completed
  const activeDelegation: ZeusDelegationView = {
    delegation_id: "del-two-run",
    zeus_thread_id: "th-1",
    project_slug: "demo-app",
    kind: "project_hermes",
    objective: "Ship checkout",
    status: "running",
    dispatched_run_ids: ["run-align-1"],
    summary: "已冻结验货单，Hermes 正在编排实现",
    created_at: "2026-12-27T10:00:00Z",
    updated_at: "2026-12-27T10:01:00Z",
  };
  const handoffEsc: EscalationView = {
    escalation_id: "esc-two-run",
    delegation_id: "del-two-run",
    zeus_thread_id: "th-1",
    run_id: "run-align-1",
    project_slug: "demo-app",
    scope: "user_inbox",
    category: "approval",
    status: "user_resolved",
    question_summary: "Confirm spec",
    ruling_payload: { post_approve_action: "handoff_hermes" },
    created_at: "2026-12-27T10:00:00Z",
    updated_at: "2026-12-27T10:00:30Z",
  };
  const vmWhileAlignCompleted = resolveHandoffExecutionViewModel({
    delegation: activeDelegation,
    escalation: handoffEsc,
    projection: alignCompleted,
  });
  assert.notEqual(vmWhileAlignCompleted.phase, "completed");
  assert.equal(vmWhileAlignCompleted.phase, "handoff_preparing");
});

test("planChapterReceiptOwnership prevents multi-chapter duplicates and keeps receipt in place under resolved escalation", () => {
  const rcptImpl = makeReceipt({ receipt_id: "rcpt-impl", run_id: "run-impl-2" });
  const rcptUnattached = makeReceipt({ receipt_id: "rcpt-extra", run_id: "run-other-9" });

  const chapter1 = {
    messages: [{ project_slug: "demo-app" }],
    delegations: [],
    escalations: [],
  };
  const chapter2 = {
    messages: [{ project_slug: "demo-app" }],
    delegations: [
      {
        delegation_id: "del-2",
        zeus_thread_id: "th-2",
        project_slug: "demo-app",
        kind: "project_hermes" as const,
        objective: "Ship feature",
        status: "completed" as const,
        dispatched_run_ids: ["run-align-1", "run-impl-2"],
        created_at: "2026-12-27T10:00:00Z",
        updated_at: "2026-12-27T10:05:00Z",
      },
    ],
    escalations: [
      {
        escalation_id: "esc-2",
        delegation_id: "del-2",
        zeus_thread_id: "th-2",
        run_id: "run-align-1",
        project_slug: "demo-app",
        scope: "user_inbox" as const,
        category: "approval" as const,
        status: "user_resolved" as const,
        question_summary: "Confirm spec",
        ruling_payload: { post_approve_action: "handoff_hermes" },
        created_at: "2026-12-27T10:00:00Z",
        updated_at: "2026-12-27T10:01:00Z",
      },
    ],
  };

  const plan = planChapterReceiptOwnership([chapter1, chapter2], {
    "demo-app": [rcptImpl, rcptUnattached],
  });

  // Escalation owns the receipt in-place; delegation yields it; chapter1 has ZERO unattached cards
  assert.equal(plan.receiptByEscalationId.get("esc-2")?.receipt_id, "rcpt-impl");
  assert.equal(plan.receiptByDelegationId.has("del-2"), false);
  assert.equal(plan.unattachedReceiptsByChapterIdx.has(0), false);
  assert.deepEqual(
    (plan.unattachedReceiptsByChapterIdx.get(1) ?? []).map((r) => r.receipt_id),
    ["rcpt-extra"],
  );
  assert.equal(plan.assignedReceiptIds.size, 2);
});

test("resolveVerdictPresentation uses Math.max across count and list lengths for zero false-green", () => {
  const receiptWithZeroCountButBlockingList = makeReceipt({
    verdict: "pass",
    blocking_count: 0,
    blocking_findings: [
      {
        finding_id: "b-1",
        severity: "blocking",
        title: "Unhandled 500",
        description: "Crash on checkout",
      },
    ],
  });
  const pres = resolveVerdictPresentation(receiptWithZeroCountButBlockingList);
  assert.equal(pres.kind, "fail");
  assert.equal(pres.tone, "error");
  assert.equal(pres.isGreenAllowed, false);
});

function makeRunSummary(overrides: Partial<RunSummary> = {}): RunSummary {
  return {
    run_id: "orch-bde3c50b17e9",
    title: "Hermes orchestration (hermes-df79097094ab)",
    mode: "execution",
    status: "running",
    state_revision: 1,
    workflow_name: "hermes_orchestrator",
    created_at: "2026-12-27T10:01:00Z",
    updated_at: "2026-12-27T10:02:00Z",
    workspace_id: "ws-1",
    workspace_name: "blacknote-v2",
    workspace_mode: "existing_repo",
    task_type: "feature",
    ball_holder: "hermes",
    active_god: "hermes",
    pending_action: null,
    worktree_branch: null,
    status_badge: "running",
    is_archived: false,
    ...overrides,
  };
}

test("findMatchingHermesOrchestratorRunIds matches live orch-* by hermes_thread_id and guards stale historical runs", () => {
  const delegation: ZeusDelegationView = {
    delegation_id: "del-blacknote",
    zeus_thread_id: "th-1",
    project_slug: "blacknote-v2",
    kind: "project_hermes",
    objective: "Implement feature",
    status: "running",
    hermes_thread_id: "hermes-df79097094ab",
    dispatched_run_ids: ["run-f37cac33001a"],
    created_at: "2026-12-27T10:00:00Z",
    updated_at: "2026-12-27T10:01:00Z",
  };

  const runs: RunSummary[] = [
    makeRunSummary({
      run_id: "run-f37cac33001a",
      title: "Stage-1 Align",
      workflow_name: "four_agent_deliberation",
      status: "completed",
    }),
    makeRunSummary({
      run_id: "orch-old-stale",
      title: "Hermes orchestration (hermes-df79097094ab)",
      status: "completed",
      created_at: "2026-12-26T08:00:00Z",
      updated_at: "2026-12-26T08:30:00Z",
    }),
    makeRunSummary({
      run_id: "orch-other-thread",
      title: "Hermes orchestration (hermes-other999999)",
      status: "running",
      created_at: "2026-12-27T10:01:30Z",
      updated_at: "2026-12-27T10:02:30Z",
    }),
    makeRunSummary({
      run_id: "orch-bde3c50b17e9",
      title: "Hermes orchestration (hermes-df79097094ab)",
      status: "running",
    }),
  ];

  assert.deepEqual(findMatchingHermesOrchestratorRunIds(delegation, runs), [
    "orch-bde3c50b17e9",
  ]);

  const merged = mergeDelegationRunIds(
    delegation.dispatched_run_ids,
    findMatchingHermesOrchestratorRunIds(delegation, runs),
  );
  assert.deepEqual(merged, ["run-f37cac33001a", "orch-bde3c50b17e9"]);

  // Without hermes_thread_id, active delegation falls back to running same-project orch-*
  const noThreadDel: ZeusDelegationView = {
    ...delegation,
    hermes_thread_id: null,
  };
  assert.deepEqual(
    findMatchingHermesOrchestratorRunIds(noThreadDel, [runs[0], runs[3]]),
    ["orch-bde3c50b17e9"],
  );

  // With explicit hermes_thread_id, never steal another thread's active orch-*
  const unmatchedThreadDel: ZeusDelegationView = {
    ...delegation,
    hermes_thread_id: "hermes-brandnew0000",
  };
  assert.deepEqual(
    findMatchingHermesOrchestratorRunIds(unmatchedThreadDel, [runs[2]]),
    [],
  );
});

test("selectActiveProjectionForDelegation prefers active hermes_orchestrator over Stage-1 run regardless of order", () => {
  const stage1Running = {
    run_id: "run-align-1",
    workflow_name: "four_agent_deliberation",
    status: "running",
    hermes_workers: [],
  } as unknown as RunProjection;
  const orchRunning = {
    run_id: "orch-live-1",
    workflow_name: "hermes_orchestrator",
    status: "running",
    hermes_workers: [
      {
        worker_id: "wrk-1",
        title: "Backend API",
        worker_role: "builder",
        status: "running",
        steps_taken: 4,
      },
    ],
  } as unknown as RunProjection;

  const picked = selectActiveProjectionForDelegation(
    ["orch-live-1", "run-align-1"],
    "run-align-1",
    {
      "run-align-1": stage1Running,
      "orch-live-1": orchRunning,
    },
  );
  assert.equal(picked?.run_id, "orch-live-1");
});

test("resolveHandoffDetailTarget prefers active orch-* run and falls back cleanly", () => {
  const delegation: ZeusDelegationView = {
    delegation_id: "del-1",
    zeus_thread_id: "th-1",
    project_slug: "blacknote-v2",
    kind: "project_hermes",
    objective: "Ship note editor",
    status: "running",
    hermes_thread_id: "hermes-df79097094ab",
    dispatched_run_ids: ["run-f37cac33001a"],
    created_at: "2026-12-27T10:00:00Z",
    updated_at: "2026-12-27T10:01:00Z",
  };
  const orchProjection = {
    run_id: "orch-bde3c50b17e9",
    workflow_name: "hermes_orchestrator",
    status: "running",
    hermes_workers: [],
  } as unknown as RunProjection;

  assert.deepEqual(
    resolveHandoffDetailTarget({
      delegation,
      projection: orchProjection,
      resolvedRunIds: ["run-f37cac33001a", "orch-bde3c50b17e9"],
    }),
    { kind: "run", runId: "orch-bde3c50b17e9" },
  );

  // Even before projection finishes loading, orch-* in resolvedRunIds wins over Stage-1 run-*
  assert.deepEqual(
    resolveHandoffDetailTarget({
      delegation,
      projection: null,
      resolvedRunIds: ["run-f37cac33001a", "orch-bde3c50b17e9"],
    }),
    { kind: "run", runId: "orch-bde3c50b17e9" },
  );

  // Before orch-* exists, falls back to latest dispatched run
  assert.deepEqual(
    resolveHandoffDetailTarget({
      delegation,
      projection: null,
      resolvedRunIds: ["run-f37cac33001a"],
    }),
    { kind: "run", runId: "run-f37cac33001a" },
  );

  // When zero run IDs exist yet, falls back to project Runs index
  assert.deepEqual(
    resolveHandoffDetailTarget({
      delegation: { ...delegation, dispatched_run_ids: [] },
      projection: null,
      resolvedRunIds: [],
    }),
    { kind: "runs", projectSlug: "blacknote-v2" },
  );
});

test("findMatchingHermesOrchestratorRunIds skips completed delegations and stale running orch-* rows", () => {
  const liveOrch = makeRunSummary({
    run_id: "orch-live-new",
    title: "Hermes orchestration (hermes-df79097094ab)",
    status: "running",
    created_at: "2026-12-27T11:00:00Z",
    updated_at: "2026-12-27T11:05:00Z",
  });
  const staleRunningOrch = makeRunSummary({
    run_id: "orch-stale-running",
    title: "Hermes orchestration (hermes-df79097094ab)",
    status: "running",
    created_at: "2026-12-26T08:00:00Z",
    updated_at: "2026-12-26T08:15:00Z",
  });

  // Completed historical delegation must NEVER match newer orch-* runs on same thread
  const completedDel: ZeusDelegationView = {
    delegation_id: "del-completed-old",
    zeus_thread_id: "th-1",
    project_slug: "blacknote-v2",
    kind: "project_hermes",
    objective: "Earlier completed work",
    status: "completed",
    hermes_thread_id: "hermes-df79097094ab",
    dispatched_run_ids: ["orch-stale-running"],
    created_at: "2026-12-26T07:55:00Z",
    updated_at: "2026-12-26T08:20:00Z",
  };
  assert.deepEqual(
    findMatchingHermesOrchestratorRunIds(completedDel, [staleRunningOrch, liveOrch]),
    [],
  );

  // Fresh active delegation must NOT absorb an idle orch-* whose updated_at predates created_at
  const freshActiveDel: ZeusDelegationView = {
    delegation_id: "del-fresh",
    zeus_thread_id: "th-1",
    project_slug: "blacknote-v2",
    kind: "project_hermes",
    objective: "New task in Stage-1",
    status: "running",
    hermes_thread_id: "hermes-df79097094ab",
    dispatched_run_ids: ["run-stage1-new"],
    created_at: "2026-12-27T10:30:00Z",
    updated_at: "2026-12-27T10:31:00Z",
  };
  assert.deepEqual(
    findMatchingHermesOrchestratorRunIds(freshActiveDel, [staleRunningOrch]),
    [],
  );
  assert.deepEqual(
    findMatchingHermesOrchestratorRunIds(freshActiveDel, [staleRunningOrch, liveOrch]),
    ["orch-live-new"],
  );
});

test("finished explorer orch-* never preempts an actively running workflow in projection or detail jump", () => {
  const finishedExplorerOrch = {
    run_id: "orch-explorer-1",
    workflow_name: "hermes_orchestrator",
    status: "running",
    hermes_workers: [
      {
        worker_id: "wrk-exp-1",
        title: "Read-only repo scan",
        worker_role: "explorer",
        status: "completed",
        steps_taken: 2,
      },
    ],
  } as unknown as RunProjection;
  const activeSdlcRun = {
    run_id: "run-impl-2",
    workflow_name: "full_sdlc_tdd",
    status: "running",
    hermes_workers: [],
  } as unknown as RunProjection;

  const picked = selectActiveProjectionForDelegation(
    ["orch-explorer-1", "run-impl-2"],
    null,
    {
      "orch-explorer-1": finishedExplorerOrch,
      "run-impl-2": activeSdlcRun,
    },
  );
  assert.equal(picked?.run_id, "run-impl-2");

  assert.deepEqual(
    resolveHandoffDetailTarget({
      delegation: {
        delegation_id: "del-mixed",
        zeus_thread_id: "th-1",
        project_slug: "blacknote-v2",
        kind: "project_hermes",
        objective: "Explore then run SDLC",
        status: "running",
        dispatched_run_ids: ["orch-explorer-1", "run-impl-2"],
        created_at: "2026-12-27T10:00:00Z",
        updated_at: "2026-12-27T10:05:00Z",
      },
      projection: picked,
      resolvedRunIds: ["orch-explorer-1", "run-impl-2"],
    }),
    { kind: "run", runId: "run-impl-2" },
  );
});

test("resolveHandoffExecutionViewModel reconciles cancelled and queued worker counts with total", () => {
  const delegation: ZeusDelegationView = {
    delegation_id: "del-reconcile",
    zeus_thread_id: "th-reconcile",
    project_slug: "blacknote-v2",
    kind: "project_hermes",
    objective: "Deliver blacknote-v2",
    status: "running",
    dispatched_run_ids: ["orch-reconcile-1"],
    created_at: "2026-12-27T10:00:00Z",
    updated_at: "2026-12-27T10:05:00Z",
  };
  const projection = {
    run_id: "orch-reconcile-1",
    workflow_name: "hermes_orchestrator",
    status: "running",
    stage_pipeline: [],
    hermes_workers: [
      { worker_id: "w-run", role: "builder", title: "Build UI", status: "running", step_count: 3 },
      { worker_id: "w-done-1", role: "backend", title: "API", status: "completed", step_count: 5 },
      { worker_id: "w-done-2", role: "ops", title: "Seed", status: "completed", step_count: 4 },
      { worker_id: "w-fail", role: "ops", title: "Smoke", status: "failed", step_count: 2 },
      { worker_id: "w-cancel-1", role: "builder", title: "Old draft 1", status: "cancelled", step_count: 1 },
      { worker_id: "w-cancel-2", role: "builder", title: "Old draft 2", status: "cancelled", step_count: 1 },
      { worker_id: "w-queue", role: "qa", title: "Pending check", status: "queued", step_count: 0 },
    ],
  } as unknown as RunProjection;

  const vm = resolveHandoffExecutionViewModel({ delegation, projection });
  assert.equal(vm.totalWorkers, 7);
  assert.equal(vm.runningWorkers, 1);
  assert.equal(vm.completedWorkers, 2);
  assert.equal(vm.failedWorkers, 1);
  assert.equal(vm.cancelledWorkers, 2);
  assert.equal(vm.queuedWorkers, 1);
  assert.equal(
    vm.runningWorkers +
      vm.completedWorkers +
      vm.failedWorkers +
      vm.cancelledWorkers +
      vm.queuedWorkers,
    vm.totalWorkers,
  );
});

test("resolveHandoffExecutionViewModel highlights verification step during verifier worker and Round 2 rework", () => {
  const delegation: ZeusDelegationView = {
    delegation_id: "del-verify-step",
    zeus_thread_id: "th-verify-step",
    project_slug: "blacknote-v2",
    kind: "project_hermes",
    objective: "Verify and rework",
    status: "running",
    dispatched_run_ids: ["orch-verify-1"],
    created_at: "2026-12-27T10:00:00Z",
    updated_at: "2026-12-27T10:05:00Z",
  };

  // Case 1: Active verifier worker transitions phase to verifying & activeStepIndex = 1
  const verifyingVm = resolveHandoffExecutionViewModel({
    delegation,
    projection: {
      run_id: "orch-verify-1",
      workflow_name: "hermes_orchestrator",
      status: "running",
      stage_pipeline: [],
      hermes_workers: [
        { worker_id: "w-build", role: "builder", title: "Implement", status: "completed", step_count: 6 },
        { worker_id: "w-ver", role: "verifier", title: "Independent Verifier", status: "running", step_count: 2 },
      ],
    } as unknown as RunProjection,
  });
  assert.equal(verifyingVm.phase, "verifying");
  assert.equal(verifyingVm.activeStepIndex, 1);

  // Case 2: Round 2 rework after Round 1 receipt keeps phase=executing while highlighting step 1
  const round1Receipt = makeReceipt({
    receipt_id: "rcpt-r1",
    run_id: "orch-verify-1",
    round_index: 1,
    verdict: "fail",
    blocking_count: 1,
  });
  const reworkVm = resolveHandoffExecutionViewModel({
    delegation,
    latestReceipt: round1Receipt,
    projection: {
      run_id: "orch-verify-1",
      workflow_name: "hermes_orchestrator",
      status: "running",
      stage_pipeline: [],
      hermes_workers: [
        { worker_id: "w-build-r2", role: "builder", title: "Round 2 fix", status: "running", step_count: 2 },
      ],
    } as unknown as RunProjection,
  });
  assert.equal(reworkVm.phase, "executing");
  assert.equal(reworkVm.activeStepIndex, 1);

  // Case 3: Pure initial execution without verifier or receipt keeps activeStepIndex = 0
  const initialVm = resolveHandoffExecutionViewModel({
    delegation,
    projection: {
      run_id: "orch-verify-1",
      workflow_name: "hermes_orchestrator",
      status: "running",
      stage_pipeline: [],
      hermes_workers: [
        { worker_id: "w-build-r1", role: "builder", title: "Initial build", status: "running", step_count: 1 },
      ],
    } as unknown as RunProjection,
  });
  assert.equal(initialVm.phase, "executing");
  assert.equal(initialVm.activeStepIndex, 0);
});

test("resolveHandoffExecutionViewModel reaches activeStepIndex=2 on completed orch-* and green PASS receipt even with summary keywords", () => {
  // Case 1: orch-* keeps runs.status="running" while delegation is completed & summary mentions 独立验货 / 红牌
  const completedDelegation: ZeusDelegationView = {
    delegation_id: "del-done",
    zeus_thread_id: "th-done",
    project_slug: "blacknote-v2",
    kind: "project_hermes",
    objective: "Finish build",
    status: "completed",
    summary: "红牌已修复，已通过独立验货并交付。",
    dispatched_run_ids: ["orch-done-1"],
    created_at: "2026-12-27T10:00:00Z",
    updated_at: "2026-12-27T10:15:00Z",
  };
  const passReceipt = makeReceipt({
    receipt_id: "rcpt-pass",
    run_id: "orch-done-1",
    verdict: "pass",
    blocking_count: 0,
    advisory_count: 0,
  });
  const doneVm = resolveHandoffExecutionViewModel({
    delegation: completedDelegation,
    latestReceipt: passReceipt,
    projection: {
      run_id: "orch-done-1",
      workflow_name: "hermes_orchestrator",
      status: "running",
      stage_pipeline: [],
      hermes_workers: [
        { worker_id: "w-ver", role: "verifier", title: "Verify", status: "completed", step_count: 5 },
        { worker_id: "w-build", role: "builder", title: "Build", status: "completed", step_count: 8 },
      ],
    } as unknown as RunProjection,
  });
  assert.equal(doneVm.phase, "completed");
  assert.equal(doneVm.activeStepIndex, 2);

  // Case 2: Green PASS receipt + zero active workers advances to step 2 even if delegation is omitted
  const greenVm = resolveHandoffExecutionViewModel({
    latestReceipt: passReceipt,
    projection: {
      run_id: "orch-done-1",
      workflow_name: "hermes_orchestrator",
      status: "running",
      stage_pipeline: [],
      hermes_workers: [
        { worker_id: "w-ver", role: "verifier", title: "Verify", status: "completed", step_count: 5 },
      ],
    } as unknown as RunProjection,
  });
  assert.equal(greenVm.phase, "completed");
  assert.equal(greenVm.activeStepIndex, 2);
});

test("resolveHandoffExecutionViewModel partitions all non-terminal queued statuses so sub-counts always equal totalWorkers", () => {
  const vm = resolveHandoffExecutionViewModel({
    projection: {
      run_id: "orch-counts",
      workflow_name: "hermes_orchestrator",
      status: "running",
      stage_pipeline: [],
      hermes_workers: [
        { worker_id: "w-1", role: "builder", title: "Run", status: "RUNNING" },
        { worker_id: "w-2", role: "builder", title: "Done", status: "completed" },
        { worker_id: "w-3", role: "ops", title: "Fail", status: "timed_out" },
        { worker_id: "w-4", role: "ops", title: "Cancel", status: "cancelled" },
        { worker_id: "w-5", role: "builder", title: "Created", status: "created" },
        { worker_id: "w-6", role: "builder", title: "Pending", status: "pending" },
        { worker_id: "w-7", role: "builder", title: "Spawning", status: "spawning" },
        { worker_id: "w-8", role: "builder", title: "Queued", status: "queued" },
      ],
    } as unknown as RunProjection,
  });
  assert.equal(vm.totalWorkers, 8);
  assert.equal(vm.runningWorkers, 1);
  assert.equal(vm.completedWorkers, 1);
  assert.equal(vm.failedWorkers, 1);
  assert.equal(vm.cancelledWorkers, 1);
  assert.equal(vm.queuedWorkers, 4);
  assert.equal(
    vm.runningWorkers +
      vm.completedWorkers +
      vm.failedWorkers +
      vm.cancelledWorkers +
      vm.queuedWorkers,
    vm.totalWorkers,
  );
});

test("filterHermesWorkersForDelegation and resolveHandoffExecutionViewModel isolate current delegation from 22 older shared-orch workers", () => {
  const delegation: ZeusDelegationView = {
    delegation_id: "del-perf-new",
    zeus_thread_id: "th-perf",
    project_slug: "blacknote-v2",
    kind: "project_hermes",
    objective: "Optimize backend query latency",
    status: "running",
    dispatched_run_ids: ["orch-shared-1"],
    created_at: "2026-12-27T17:00:00Z",
    updated_at: "2026-12-27T17:00:30Z",
  };

  const historicalWorkers = Array.from({ length: 22 }, (_, idx) => ({
    worker_id: `wrk-hist-${idx + 1}`,
    thread_id: "hermes-shared",
    title: `Historical worker ${idx + 1}`,
    role: "builder",
    status: idx < 17 ? "completed" : idx < 20 ? "failed" : "cancelled",
    step_count: 5,
    started_at: "2026-12-27T10:00:00Z",
    updated_at: "2026-12-27T10:05:00Z",
    finished_at: "2026-12-27T10:05:00Z",
  }));

  const currentWorkers = [
    {
      worker_id: "wrk-cur-1",
      thread_id: "hermes-shared",
      title: "Profile SQLite query hotspots",
      role: "builder",
      status: "running",
      step_count: 2,
      last_action: "Benchmarking /api/notes",
      started_at: "2026-12-27T17:00:04Z",
      updated_at: "2026-12-27T17:00:25Z",
    },
    {
      worker_id: "wrk-cur-2",
      thread_id: "hermes-shared",
      title: "Add covering index on notes",
      role: "builder",
      status: "completed",
      step_count: 4,
      summary: "Index reduced p95 from 210ms to 18ms",
      started_at: "2026-12-27T16:59:57Z", // within 5s clock-skew tolerance
      updated_at: "2026-12-27T17:00:20Z",
      finished_at: "2026-12-27T17:00:20Z",
    },
  ];

  const projection = {
    run_id: "orch-shared-1",
    workflow_name: "hermes_orchestrator",
    status: "running",
    stage_pipeline: [],
    hermes_workers: [...currentWorkers, ...historicalWorkers],
  } as unknown as RunProjection;

  const vm = resolveHandoffExecutionViewModel({
    delegation,
    projection,
    nowMs: Date.parse("2026-12-27T17:00:40Z"),
  });

  assert.equal(vm.isHermesFlow, true);
  assert.equal(vm.isSpecHandoff, false);
  assert.equal(vm.phase, "executing");
  assert.equal(vm.totalWorkers, 2);
  assert.equal(vm.runningWorkers, 1);
  assert.equal(vm.completedWorkers, 1);
  assert.equal(vm.failedWorkers, 0);
  assert.equal(vm.cancelledWorkers, 0);
  assert.equal(vm.hiddenHistoricalWorkerCount, 22);
  assert.deepEqual(
    vm.workers.map((w) => w.workerId),
    ["wrk-cur-1", "wrk-cur-2"],
  );
  // Direct dispatch must not display frozen acceptance spec copy.
  assert.equal(vm.phaseBadge, "Hermes 执行中");
  assert.equal(vm.headline, "Hermes 正在编排执行");
  assert.doesNotMatch(vm.headline, /已冻结验货单/);
  assert.doesNotMatch(vm.subcopy, /已确认验货单/);
  assert.match(vm.subcopy, /正在按当前指令拆解并派发执行单元/);
});

test("filterHermesWorkersForDelegation prioritizes exact delegation_id and always keeps running workers", () => {
  const delegation: ZeusDelegationView = {
    delegation_id: "del-round-2",
    zeus_thread_id: "th-1",
    project_slug: "blacknote-v2",
    kind: "project_hermes",
    objective: "Second quick turn",
    status: "running",
    dispatched_run_ids: ["orch-shared-1"],
    created_at: "2026-12-27T17:00:00Z",
    updated_at: "2026-12-27T17:00:05Z",
  };

  const rawWorkers = [
    {
      worker_id: "wrk-prev-same-second",
      thread_id: "hermes-1",
      delegation_id: "del-round-1",
      title: "Previous turn done",
      role: "builder",
      status: "completed",
      started_at: "2026-12-27T17:00:00Z",
      updated_at: "2026-12-27T17:00:01Z",
    },
    {
      worker_id: "wrk-prev-still-running",
      thread_id: "hermes-1",
      delegation_id: "del-round-1",
      title: "Still actively running",
      role: "builder",
      status: "running",
      started_at: "2026-12-27T16:00:00Z",
      updated_at: "2026-12-27T17:00:04Z",
    },
    {
      worker_id: "wrk-current-match",
      thread_id: "hermes-1",
      delegation_id: "del-round-2",
      title: "Current turn completed",
      role: "builder",
      status: "completed",
      started_at: "2026-12-27T17:00:02Z",
      updated_at: "2026-12-27T17:00:04Z",
    },
  ] as unknown as RunProjection["hermes_workers"];

  const result = filterHermesWorkersForDelegation(rawWorkers, delegation);
  assert.equal(result.hiddenHistoricalCount, 1);
  assert.deepEqual(
    result.workers.map((w) => w.worker_id),
    ["wrk-prev-still-running", "wrk-current-match"],
  );
});

test("resolveHandoffExecutionViewModel distinguishes spec handoff vs direct dispatch copy cleanly", () => {
  const directDelegation: ZeusDelegationView = {
    delegation_id: "del-direct-1",
    zeus_thread_id: "th-direct",
    project_slug: "blacknote-v2",
    kind: "project_hermes",
    objective: "Speed up search endpoint",
    status: "running",
    dispatched_run_ids: ["orch-1"],
    created_at: "2026-12-27T18:00:00Z",
    updated_at: "2026-12-27T18:00:02Z",
  };
  const historicalOnlyProj = {
    run_id: "orch-1",
    workflow_name: "hermes_orchestrator",
    status: "paused",
    stage_pipeline: [],
    hermes_workers: [
      {
        worker_id: "wrk-old",
        thread_id: "hermes-1",
        title: "Old task",
        role: "builder",
        status: "completed",
        started_at: "2026-12-27T11:00:00Z",
        updated_at: "2026-12-27T11:05:00Z",
      },
    ],
  } as unknown as RunProjection;

  const directVm = resolveHandoffExecutionViewModel({
    delegation: directDelegation,
    projection: historicalOnlyProj,
  });
  assert.equal(directVm.isHermesFlow, true);
  assert.equal(directVm.isSpecHandoff, false);
  assert.equal(directVm.phase, "handoff_preparing");
  assert.equal(directVm.totalWorkers, 0);
  assert.equal(directVm.hiddenHistoricalWorkerCount, 1);
  assert.equal(directVm.phaseBadge, "已派发 Hermes");
  assert.equal(directVm.headline, "Hermes 正在编排执行");
  assert.doesNotMatch(directVm.subcopy, /验货单/);

  const specEscalation: EscalationView = {
    escalation_id: "esc-spec-1",
    delegation_id: "del-spec-1",
    zeus_thread_id: "th-spec",
    run_id: "run-align-1",
    project_slug: "blacknote-v2",
    scope: "user_inbox",
    category: "approval",
    pause_kind: "four_agent_spec_ruling",
    status: "user_resolved",
    question_summary: "Approve frozen spec",
    ruling_payload: {
      selected_option_id: "handoff_hermes",
      post_approve_action: "handoff_hermes",
    },
    created_at: "2026-12-27T18:00:00Z",
    updated_at: "2026-12-27T18:01:00Z",
  };
  const specVm = resolveHandoffExecutionViewModel({
    delegation: { ...directDelegation, delegation_id: "del-spec-1" },
    escalation: specEscalation,
    projection: historicalOnlyProj,
  });
  assert.equal(specVm.isSpecHandoff, true);
  assert.equal(specVm.phaseBadge, "已交棒 Hermes");
  assert.equal(specVm.headline, "已冻结验货单，Hermes 正在编排实现");
  assert.match(specVm.subcopy, /已确认验货单并交棒给 Hermes 开始实现/);
});

test("filterHermesWorkersForDelegation keeps same-wave legacy siblings of an active worker without pulling in older rounds", () => {
  const delegation: ZeusDelegationView = {
    delegation_id: "del-rework-2",
    zeus_thread_id: "th-1",
    project_slug: "blacknote-v2",
    kind: "project_hermes",
    objective: "Deliver BlackNote v2",
    status: "running",
    dispatched_run_ids: ["orch-shared-rework"],
    created_at: "2026-12-27T17:02:00Z",
    updated_at: "2026-12-27T17:02:00Z",
  };

  const rawWorkers = [
    {
      worker_id: "wrk-wave-run",
      thread_id: "hermes-1",
      title: "Current wave active builder",
      role: "builder",
      status: "running",
      started_at: "2026-12-27T17:00:00Z",
      updated_at: "2026-12-27T17:02:00Z",
    },
    {
      worker_id: "wrk-wave-cancelled",
      thread_id: "hermes-1",
      title: "Current wave cancelled sibling",
      role: "builder",
      status: "cancelled",
      started_at: "2026-12-27T17:00:00Z",
      updated_at: "2026-12-27T17:00:30Z",
    },
    {
      worker_id: "wrk-wave-done",
      thread_id: "hermes-1",
      title: "Current wave completed sibling",
      role: "backend",
      status: "completed",
      started_at: "2026-12-27T17:00:01Z",
      updated_at: "2026-12-27T17:01:00Z",
    },
    {
      worker_id: "wrk-older-7h",
      thread_id: "hermes-1",
      title: "Seven-hour-old historical worker",
      role: "builder",
      status: "completed",
      started_at: "2026-12-27T10:00:00Z",
      updated_at: "2026-12-27T10:05:00Z",
    },
  ] as unknown as RunProjection["hermes_workers"];

  const result = filterHermesWorkersForDelegation(rawWorkers, delegation);
  assert.equal(result.hiddenHistoricalCount, 1);
  assert.deepEqual(
    result.workers.map((w) => w.worker_id),
    ["wrk-wave-run", "wrk-wave-cancelled", "wrk-wave-done"],
  );
});

test("filterHermesWorkersForDelegation uses escalation.created_at before updated_at when delegation is absent", () => {
  const escalation: EscalationView = {
    escalation_id: "esc-standalone-1",
    delegation_id: "del-standalone-1",
    zeus_thread_id: "th-1",
    run_id: "orch-1",
    project_slug: "blacknote-v2",
    scope: "user_inbox",
    category: "approval",
    pause_kind: "four_agent_spec_ruling",
    status: "applied",
    question_summary: "Approve spec",
    ruling_payload: { post_approve_action: "handoff_hermes" },
    created_at: "2026-12-27T18:00:00Z",
    updated_at: "2026-12-27T18:02:00Z",
  };

  const rawWorkers = [
    {
      worker_id: "wrk-during-ruling",
      thread_id: "hermes-1",
      title: "Ran during synchronous resume",
      role: "builder",
      status: "completed",
      started_at: "2026-12-27T18:00:10Z",
      updated_at: "2026-12-27T18:01:00Z",
    },
    {
      worker_id: "wrk-before-ruling",
      thread_id: "hermes-1",
      title: "Ran hours earlier",
      role: "builder",
      status: "completed",
      started_at: "2026-12-27T11:00:00Z",
      updated_at: "2026-12-27T11:05:00Z",
    },
  ] as unknown as RunProjection["hermes_workers"];

  const result = filterHermesWorkersForDelegation(rawWorkers, null, escalation);
  assert.equal(result.hiddenHistoricalCount, 1);
  assert.deepEqual(
    result.workers.map((w) => w.worker_id),
    ["wrk-during-ruling"],
  );
});

test("extractReceiptCriteria prefers backend criterion_summary and falls back cleanly to sorted items", () => {
  const withSummary = makeReceipt({
    criterion_summary: [
      {
        id: "REQ-01",
        title: "First criterion",
        status: "passed",
        evidence_count: 2,
        source: "acceptance_spec",
        observed: "Verified in Chromium",
      },
    ],
  });
  const fromSummary = extractReceiptCriteria(withSummary);
  assert.equal(fromSummary.length, 1);
  assert.equal(fromSummary[0].id, "REQ-01");
  assert.equal(fromSummary[0].evidence_count, 2);

  const legacy = makeReceipt({
    criterion_summary: [],
    items: [
      { item_id: "HOLD-1", source: "holdout", title: "Holdout", status: "passed", evidence_summary: "ok" },
      { item_id: "REQ-2", source: "acceptance_spec", title: "Spec", status: "failed", evidence_summary: "err" },
    ],
  });
  assert.deepEqual(
    extractReceiptCriteria(legacy).map((c) => c.id),
    ["REQ-2", "HOLD-1"],
  );
});

test("planChapterReceiptOwnership promotes receipt to chapter bottom when newer delivery reply exists", () => {
  const rcpt = makeReceipt({
    receipt_id: "rcpt-latest-delivery",
    run_id: "run-impl-9",
    delegation_id: "del-9",
  });
  const chapter = {
    messages: [
      { role: "user", created_at: "2026-12-27T10:00:00Z", project_slug: "demo-app" },
      { role: "assistant", created_at: "2026-12-27T10:15:00Z", project_slug: "demo-app" },
    ],
    delegations: [
      {
        delegation_id: "del-9",
        zeus_thread_id: "th-9",
        project_slug: "demo-app",
        kind: "project_hermes" as const,
        objective: "Ship checkout",
        status: "completed" as const,
        dispatched_run_ids: ["run-impl-9"],
        summary: "Delivered",
        created_at: "2026-12-27T10:00:30Z",
        updated_at: "2026-12-27T10:14:00Z",
      },
    ],
    escalations: [
      {
        escalation_id: "esc-old-9",
        delegation_id: "del-9",
        zeus_thread_id: "th-9",
        run_id: "run-align-9",
        project_slug: "demo-app",
        scope: "user_inbox" as const,
        category: "approval" as const,
        status: "user_resolved" as const,
        question_summary: "Approve spec",
        ruling_payload: { post_approve_action: "handoff_hermes" },
        created_at: "2026-12-27T10:00:40Z",
        updated_at: "2026-12-27T10:01:00Z",
      },
    ],
  };

  const plan = planChapterReceiptOwnership([chapter], { "demo-app": [rcpt] });
  assert.equal(plan.receiptByEscalationId.has("esc-old-9"), false);
  assert.equal(plan.receiptByDelegationId.has("del-9"), false);
  assert.deepEqual(
    (plan.deliveryReceiptsByChapterIdx.get(0) ?? []).map((r) => r.receipt_id),
    ["rcpt-latest-delivery"],
  );
  assert.equal(plan.assignedReceiptIds.size, 1);
});

test("resolveEffectiveRunStatus and computeUnifiedActiveCount keep three surfaces aligned", () => {
  const staleCreatedWithStage04 = {
    run_id: "run-s04",
    status: "created",
    stage_pipeline: [{ id: "execute", label: "执行", status: "active" }],
    workflow: { node_statuses: { execute: "running" } },
    hermes_workers: [],
  } as unknown as RunProjection;
  assert.equal(resolveEffectiveRunStatus(staleCreatedWithStage04), "running");

  const completedProj = {
    run_id: "run-done",
    status: "completed",
    stage_pipeline: [],
    hermes_workers: [],
  } as unknown as RunProjection;
  assert.equal(resolveEffectiveRunStatus(completedProj), "completed");

  const activeCountWithDirectRun = computeUnifiedActiveCount({
    snapshot: {
      running_delegation_count: 0,
      projects: [{ active_delegation_count: 0, active_run_count: 2 }],
    } as unknown as Parameters<typeof computeUnifiedActiveCount>[0]["snapshot"],
  });
  assert.equal(activeCountWithDirectRun, 2);

  // Delivered pass_with_advisories settles handoff card cleanly (no stale executing copy)
  const settledAdvisoryVm = resolveHandoffExecutionViewModel({
    delegation: {
      delegation_id: "del-adv",
      zeus_thread_id: "th-1",
      project_slug: "demo-app",
      kind: "project_hermes",
      objective: "Ship",
      status: "running",
      dispatched_run_ids: ["orch-adv"],
      summary: "已冻结验货单，Hermes 正在编排实现",
      created_at: "2026-12-27T10:00:00Z",
      updated_at: "2026-12-27T10:05:00Z",
    },
    latestReceipt: makeReceipt({
      verdict: "pass",
      advisory_count: 1,
      advisory_findings: [
        { finding_id: "a-1", severity: "advisory", title: "Minor spacing", description: "4px gap" },
      ],
    }),
  });
  assert.equal(settledAdvisoryVm.phase, "completed");
  assert.equal(settledAdvisoryVm.activeStepIndex, 2);
});

test("computeUnifiedActiveCount reconciles settled project delegations without dropping unseen scratch runs", () => {
  const completedProj = {
    run_id: "run-settled-1",
    status: "completed",
    stage_pipeline: [],
    hermes_workers: [],
  } as unknown as RunProjection;

  // Carbon R1 P1-1a: settled project delegation deducts from both serverRunning and project.active_delegation_count
  const settledCount = computeUnifiedActiveCount({
    snapshot: {
      running_delegation_count: 1,
      projects: [{ slug: "demo-app", active_delegation_count: 1, active_run_count: 0 }],
    } as unknown as Parameters<typeof computeUnifiedActiveCount>[0]["snapshot"],
    chaptersById: {
      "th-1": {
        delegations: [
          {
            delegation_id: "del-settled-1",
            project_slug: "demo-app",
            status: "running",
            dispatched_run_ids: ["run-settled-1"],
          },
        ],
      } as unknown as NonNullable<Parameters<typeof computeUnifiedActiveCount>[0]["chaptersById"]>[string],
    },
    projectionsByRunId: { "run-settled-1": completedProj },
  });
  assert.equal(settledCount, 0);

  // Carbon R1 P1-1b: historical completed delegation in loaded chapter must NOT zero out unseen scratch delegation
  const unseenScratchCount = computeUnifiedActiveCount({
    snapshot: {
      running_delegation_count: 1,
      projects: [{ slug: "demo-app", active_delegation_count: 0, active_run_count: 0 }],
    } as unknown as Parameters<typeof computeUnifiedActiveCount>[0]["snapshot"],
    chaptersById: {
      "th-hist": {
        delegations: [
          {
            delegation_id: "del-old-done",
            project_slug: "demo-app",
            status: "completed",
            dispatched_run_ids: ["run-settled-1"],
          },
        ],
      } as unknown as NonNullable<Parameters<typeof computeUnifiedActiveCount>[0]["chaptersById"]>[string],
    },
  });
  assert.equal(unseenScratchCount, 1);
});

test("matchLatestReceiptForRunIds refuses receipt tagged with a different delegation_id on shared orch-* run", () => {
  const del2Receipt = makeReceipt({
    receipt_id: "rcpt-del-2",
    run_id: "orch-shared-1",
    delegation_id: "del-2",
  });
  assert.equal(
    matchLatestReceiptForRunIds([del2Receipt], ["orch-shared-1"], "del-1"),
    null,
  );
  assert.equal(
    matchLatestReceiptForRunIds([del2Receipt], ["orch-shared-1"], "del-2")?.receipt_id,
    "rcpt-del-2",
  );
});

test("formatDualLayerPlanProgress and resolveHandoffExecutionViewModel surface same-source plan_progress", () => {
  assert.equal(formatDualLayerPlanProgress(null), null);
  assert.equal(
    formatDualLayerPlanProgress({
      completed_facts: 2,
      running_facts: 1,
      planned_remaining: 2,
      includes_verify_fence: true,
      has_soft_plan: true,
      next_step_label: "Test-Diff 审计 & Argus 独立验货",
    }),
    "已完成 2 · 进行中 1 · 计划剩余 2（含独立验货）",
  );
  assert.equal(
    formatDualLayerPlanProgress({
      completed_facts: 3,
      running_facts: 0,
      planned_remaining: 0,
      includes_verify_fence: false,
      has_soft_plan: true,
      next_step_label: null,
    }),
    "已完成 3 · 进行中 0 · 计划已收敛",
  );

  const vm = resolveHandoffExecutionViewModel({
    delegation: {
      delegation_id: "del-plan-prog",
      zeus_thread_id: "th-plan-prog",
      project_slug: "demo-app",
      kind: "project_hermes",
      objective: "Build dual-layer topology",
      status: "running",
      dispatched_run_ids: ["orch-plan-prog"],
      created_at: "2026-12-28T10:00:00Z",
      updated_at: "2026-12-28T10:02:00Z",
    },
    projection: {
      run_id: "orch-plan-prog",
      workflow_name: "hermes_orchestrator",
      status: "running",
      stage_pipeline: [],
      hermes_workers: [
        { worker_id: "w-1", role: "builder", title: "Backend", status: "completed", step_count: 4 },
        { worker_id: "w-2", role: "builder", title: "Frontend", status: "running", step_count: 2 },
      ],
      dynamic_execution_graph: {
        mode: "dynamic_hermes",
        nodes: [],
        edges: [],
        role_breakdown: [],
        plan_progress: {
          completed_facts: 1,
          running_facts: 1,
          planned_remaining: 3,
          includes_verify_fence: true,
          has_soft_plan: true,
          next_step_label: "补齐契约测试",
        },
      },
    } as unknown as RunProjection,
  });
  assert.equal(vm.planProgressSummary, "已完成 1 · 进行中 1 · 计划剩余 3（含独立验货）");
  assert.equal(vm.planProgress?.next_step_label, "补齐契约测试");
});

test("planChapterReceiptOwnership blocks cross-session historical receipts older than first chapter start", () => {
  const stalePrevSessionReceipt = makeReceipt({
    receipt_id: "rcpt-auth-old",
    run_id: "orch-auth-old",
    project_slug: "blacknote-v2",
    verdict: "pass_with_advisories",
    advisory_count: 1,
    summary: "Auth modal displays duplicated validation error message",
    created_at: "2026-12-29T08:30:00Z",
  });

  const newTaskChapter = {
    thread: { thread_id: "th-f6-session", created_at: "2026-12-29T10:00:00Z" },
    messages: [
      { role: "user", created_at: "2026-12-29T10:00:05Z", project_slug: "blacknote-v2" },
      { role: "assistant", created_at: "2026-12-29T10:01:00Z", project_slug: "blacknote-v2" },
    ],
    delegations: [
      {
        delegation_id: "del-f6",
        zeus_thread_id: "th-f6-session",
        project_slug: "blacknote-v2",
        kind: "project_hermes" as const,
        objective: "Implement F6 in-app notification center",
        status: "running" as const,
        dispatched_run_ids: ["run-f6-align"],
        created_at: "2026-12-29T10:00:10Z",
        updated_at: "2026-12-29T10:00:50Z",
      },
    ],
    escalations: [],
  };

  const plan = planChapterReceiptOwnership(
    [newTaskChapter],
    { "blacknote-v2": [stalePrevSessionReceipt] },
    2,
    { currentSessionId: "th-f6-session" },
  );

  assert.equal(plan.unattachedReceiptsByChapterIdx.size, 0);
  assert.equal(plan.deliveryReceiptsByChapterIdx.size, 0);
  assert.equal(plan.assignedReceiptIds.size, 0);
});

test("planChapterReceiptOwnership rejects foreign session_id or delegation_id without starving valid receipts", () => {
  const foreignSessionReceipt = {
    ...makeReceipt({
      receipt_id: "rcpt-foreign-sess",
      run_id: "orch-foreign-sess",
      project_slug: "blacknote-v2",
      created_at: "2026-12-29T10:05:00Z",
    }),
    zeus_session_id: "sess-other",
  } as VerificationReceiptView;

  const foreignDelegationReceipt = makeReceipt({
    receipt_id: "rcpt-foreign-del",
    run_id: "orch-foreign-del",
    project_slug: "blacknote-v2",
    delegation_id: "del-other-thread",
    created_at: "2026-12-29T10:06:00Z",
  });

  const validInSessionReceipt = {
    ...makeReceipt({
      receipt_id: "rcpt-valid-current",
      run_id: "orch-valid-current",
      project_slug: "blacknote-v2",
      created_at: "2026-12-29T10:07:00Z",
    }),
    zeus_session_id: "sess-current",
  } as VerificationReceiptView;

  const chapter = {
    thread: { thread_id: "th-current", created_at: "2026-12-29T10:00:00Z" },
    messages: [
      { role: "user", created_at: "2026-12-29T10:00:00Z", project_slug: "blacknote-v2" },
    ],
    delegations: [],
    escalations: [],
  };

  const plan = planChapterReceiptOwnership(
    [chapter],
    {
      "blacknote-v2": [
        foreignSessionReceipt,
        foreignDelegationReceipt,
        validInSessionReceipt,
      ],
    },
    1,
    { currentSessionId: "sess-current" },
  );

  assert.deepEqual(
    (plan.unattachedReceiptsByChapterIdx.get(0) ?? []).map((r) => r.receipt_id),
    ["rcpt-valid-current"],
  );
  assert.equal(plan.assignedReceiptIds.has("rcpt-foreign-sess"), false);
  assert.equal(plan.assignedReceiptIds.has("rcpt-foreign-del"), false);
});

test("planChapterReceiptOwnership anchors same-session unattached receipts to historical chapter instead of teleporting to newer task chapter", () => {
  const receiptTaskA = makeReceipt({
    receipt_id: "rcpt-task-a",
    run_id: "orch-task-a",
    project_slug: "blacknote-v2",
    verdict: "pass_with_advisories",
    advisory_count: 1,
    summary: "Auth modal displays duplicated validation error message",
    created_at: "2026-12-29T09:20:00Z",
  });
  const receiptTaskB = makeReceipt({
    receipt_id: "rcpt-task-b",
    run_id: "orch-task-b",
    project_slug: "blacknote-v2",
    verdict: "pass",
    summary: "F6 notification center verified",
    created_at: "2026-12-29T10:25:00Z",
  });

  const chapterTaskA = {
    thread: { thread_id: "th-task-a", created_at: "2026-12-29T09:00:00Z" },
    messages: [
      { role: "user", created_at: "2026-12-29T09:00:00Z", project_slug: "blacknote-v2" },
      { role: "assistant", created_at: "2026-12-29T09:21:00Z", project_slug: "blacknote-v2" },
    ],
    delegations: [
      {
        delegation_id: "del-task-a",
        zeus_thread_id: "th-task-a",
        project_slug: "blacknote-v2",
        kind: "project_hermes" as const,
        objective: "Fix auth modal validation",
        status: "completed" as const,
        dispatched_run_ids: ["run-align-a"],
        created_at: "2026-12-29T09:00:10Z",
        updated_at: "2026-12-29T09:20:30Z",
      },
    ],
    escalations: [],
  };

  const chapterTaskB = {
    thread: { thread_id: "th-task-b", created_at: "2026-12-29T10:00:00Z" },
    messages: [
      { role: "user", created_at: "2026-12-29T10:00:00Z", project_slug: "blacknote-v2" },
      { role: "assistant", created_at: "2026-12-29T10:01:00Z", project_slug: "blacknote-v2" },
    ],
    delegations: [
      {
        delegation_id: "del-task-b",
        zeus_thread_id: "th-task-b",
        project_slug: "blacknote-v2",
        kind: "project_hermes" as const,
        objective: "Implement F6 notification center",
        status: "running" as const,
        dispatched_run_ids: ["run-align-b"],
        created_at: "2026-12-29T10:00:10Z",
        updated_at: "2026-12-29T10:00:50Z",
      },
    ],
    escalations: [],
  };

  // While Task B is still running (no Task B receipt yet), Task A's receipt stays on chapter 0.
  const planWhileBRunning = planChapterReceiptOwnership(
    [chapterTaskA, chapterTaskB],
    { "blacknote-v2": [receiptTaskA] },
    2,
    { currentSessionId: "th-task-b" },
  );
  assert.deepEqual(
    (planWhileBRunning.unattachedReceiptsByChapterIdx.get(0) ?? []).map((r) => r.receipt_id),
    ["rcpt-task-a"],
  );
  assert.equal(planWhileBRunning.unattachedReceiptsByChapterIdx.has(1), false);

  // Once Task B finishes and emits a receipt >= chapter 1 start, chapter 1 shows Task B's receipt.
  const planAfterBDone = planChapterReceiptOwnership(
    [chapterTaskA, chapterTaskB],
    { "blacknote-v2": [receiptTaskB, receiptTaskA] },
    2,
    { currentSessionId: "th-task-b" },
  );
  assert.deepEqual(
    (planAfterBDone.unattachedReceiptsByChapterIdx.get(0) ?? []).map((r) => r.receipt_id),
    ["rcpt-task-a"],
  );
  assert.deepEqual(
    (planAfterBDone.unattachedReceiptsByChapterIdx.get(1) ?? []).map((r) => r.receipt_id),
    ["rcpt-task-b"],
  );
});

test("planChapterReceiptOwnership prevents older same-chapter task receipt from floating below a newer task", () => {
  const receiptA = makeReceipt({
    receipt_id: "rcpt-same-ch-a",
    run_id: "run-impl-a",
    project_slug: "blacknote-v2",
    delegation_id: "del-same-ch-a",
    created_at: "2026-12-29T09:15:00Z",
  });
  const unattachedOldA = makeReceipt({
    receipt_id: "rcpt-same-ch-unattached-a",
    run_id: "orch-unattached-a",
    project_slug: "blacknote-v2",
    created_at: "2026-12-29T09:16:00Z",
  });

  const singleChapterTwoTasks = {
    thread: { thread_id: "th-shared", created_at: "2026-12-29T09:00:00Z" },
    messages: [
      { role: "user", created_at: "2026-12-29T09:00:00Z", project_slug: "blacknote-v2" },
      { role: "assistant", created_at: "2026-12-29T09:17:00Z", project_slug: "blacknote-v2" },
      { role: "user", created_at: "2026-12-29T10:00:00Z", project_slug: "blacknote-v2" },
      { role: "assistant", created_at: "2026-12-29T10:01:00Z", project_slug: "blacknote-v2" },
    ],
    delegations: [
      {
        delegation_id: "del-same-ch-a",
        zeus_thread_id: "th-shared",
        project_slug: "blacknote-v2",
        kind: "project_hermes" as const,
        objective: "Fix auth modal",
        status: "completed" as const,
        dispatched_run_ids: ["run-impl-a"],
        created_at: "2026-12-29T09:00:10Z",
        updated_at: "2026-12-29T09:16:30Z",
      },
      {
        delegation_id: "del-same-ch-b",
        zeus_thread_id: "th-shared",
        project_slug: "blacknote-v2",
        kind: "project_hermes" as const,
        objective: "Implement F6 notification center",
        status: "running" as const,
        dispatched_run_ids: ["run-align-b"],
        created_at: "2026-12-29T10:00:10Z",
        updated_at: "2026-12-29T10:00:40Z",
      },
    ],
    escalations: [],
  };

  const plan = planChapterReceiptOwnership(
    [singleChapterTwoTasks],
    { "blacknote-v2": [unattachedOldA, receiptA] },
    2,
    { currentSessionId: "th-shared" },
  );

  // Task A's explicitly matched receipt stays inline with del-same-ch-a, not promoted under Task B.
  assert.equal(plan.receiptByDelegationId.get("del-same-ch-a")?.receipt_id, "rcpt-same-ch-a");
  assert.equal(plan.deliveryReceiptsByChapterIdx.size, 0);
  // Pre-Task-B unattached receipt is not dumped below Task B's active delegation.
  assert.equal(plan.unattachedReceiptsByChapterIdx.size, 0);
});

test("planChapterReceiptOwnership honors matchedRunIdsByDelegation and ignores pre-project chapter idle timestamps", () => {
  const preProjectReceipt = makeReceipt({
    receipt_id: "rcpt-pre-mention",
    run_id: "orch-pre-mention",
    project_slug: "blacknote-v2",
    created_at: "2026-12-29T08:30:00Z",
  });
  const matchedRound2 = makeReceipt({
    receipt_id: "rcpt-f6-r2",
    run_id: "orch-f6-live",
    project_slug: "blacknote-v2",
    delivery_group_key: "orch-f6-live",
    round_index: 2,
    created_at: "2026-12-29T10:12:00Z",
  });
  const matchedRound1 = makeReceipt({
    receipt_id: "rcpt-f6-r1",
    run_id: "orch-f6-live",
    project_slug: "blacknote-v2",
    delivery_group_key: "orch-f6-live",
    round_index: 1,
    created_at: "2026-12-29T10:08:00Z",
  });

  const chapter = {
    thread: { thread_id: "th-idle", created_at: "2026-12-29T08:00:00Z" },
    messages: [
      { role: "user", created_at: "2026-12-29T08:05:00Z", project_slug: null },
      { role: "user", created_at: "2026-12-29T10:00:00Z", project_slug: "blacknote-v2" },
    ],
    delegations: [
      {
        delegation_id: "del-f6-live",
        zeus_thread_id: "th-idle",
        project_slug: "blacknote-v2",
        kind: "project_hermes" as const,
        objective: "Ship F6 notifications",
        status: "running" as const,
        dispatched_run_ids: ["run-align-f6"],
        created_at: "2026-12-29T10:00:10Z",
        updated_at: "2026-12-29T10:10:00Z",
      },
    ],
    escalations: [],
  };

  const plan = planChapterReceiptOwnership(
    [chapter],
    { "blacknote-v2": [matchedRound2, matchedRound1, preProjectReceipt] },
    2,
    {
      currentSessionId: "th-idle",
      matchedRunIdsByDelegation: { "del-f6-live": ["orch-f6-live"] },
    },
  );

  assert.equal(plan.receiptByDelegationId.get("del-f6-live")?.receipt_id, "rcpt-f6-r2");
  assert.equal(plan.unattachedReceiptsByChapterIdx.size, 0);
  assert.equal(plan.assignedReceiptIds.has("rcpt-pre-mention"), false);
  assert.equal(plan.assignedReceiptIds.has("rcpt-f6-r1"), false);
});

test("planChapterReceiptOwnership and matchLatestReceiptForRunIds guard heuristic shared orch-* runs against stale and foreign receipts", () => {
  const staleSharedOrchReceipt = {
    ...makeReceipt({
      receipt_id: "rcpt-shared-old",
      run_id: "orch-shared",
      project_slug: "blacknote-v2",
      created_at: "2026-12-29T08:30:00Z",
    }),
    zeus_session_id: "",
    session_id: "sess-prev",
  } as VerificationReceiptView;

  const foreignLaterSharedOrchReceipt = {
    ...makeReceipt({
      receipt_id: "rcpt-shared-foreign-later",
      run_id: "orch-shared",
      project_slug: "blacknote-v2",
      created_at: "2026-12-29T10:15:00Z",
    }),
    zeus_session_id: "",
    session_id: "sess-other",
  } as VerificationReceiptView;

  const freshCurrentSharedOrchReceipt = makeReceipt({
    receipt_id: "rcpt-shared-fresh",
    run_id: "orch-shared",
    project_slug: "blacknote-v2",
    created_at: "2026-12-29T10:20:00Z",
  });

  const newChapter = {
    thread: { thread_id: "th-f6-session", created_at: "2026-12-29T10:00:00Z" },
    messages: [
      { role: "user", created_at: "2026-12-29T10:00:05Z", project_slug: "blacknote-v2" },
      { role: "assistant", created_at: "2026-12-29T10:01:00Z", project_slug: "blacknote-v2" },
    ],
    delegations: [
      {
        delegation_id: "del-f6",
        zeus_thread_id: "th-f6-session",
        project_slug: "blacknote-v2",
        kind: "project_hermes" as const,
        objective: "Implement F6 notifications",
        status: "running" as const,
        dispatched_run_ids: ["run-f6-align"],
        created_at: "2026-12-29T10:00:10Z",
        updated_at: "2026-12-29T10:00:50Z",
      },
    ],
    escalations: [],
  };

  // Cross-session stale or foreign receipts on shared orch-* must never bind to running del-f6.
  const planBlocked = planChapterReceiptOwnership(
    [newChapter],
    { "blacknote-v2": [foreignLaterSharedOrchReceipt, staleSharedOrchReceipt] },
    2,
    {
      currentSessionId: "th-f6-session",
      matchedRunIdsByDelegation: { "del-f6": ["orch-shared"] },
    },
  );
  assert.equal(planBlocked.receiptByDelegationId.size, 0);
  assert.equal(planBlocked.deliveryReceiptsByChapterIdx.size, 0);
  assert.equal(planBlocked.unattachedReceiptsByChapterIdx.size, 0);

  // Direct matchLatestReceiptForRunIds enforces the same guard for delLatestReceipt / escLatestReceipt.
  assert.equal(
    matchLatestReceiptForRunIds(
      [foreignLaterSharedOrchReceipt, staleSharedOrchReceipt],
      ["run-f6-align"],
      "del-f6",
      {
        heuristicRunIds: ["orch-shared"],
        minReceiptCreatedAt: "2026-12-29T10:00:10Z",
        allowedSessionIds: new Set(["th-f6-session"]),
      },
    ),
    null,
  );
  assert.equal(
    matchLatestReceiptForRunIds(
      [freshCurrentSharedOrchReceipt, staleSharedOrchReceipt],
      ["run-f6-align"],
      "del-f6",
      {
        heuristicRunIds: ["orch-shared"],
        minReceiptCreatedAt: "2026-12-29T10:00:10Z",
        allowedSessionIds: new Set(["th-f6-session"]),
      },
    )?.receipt_id,
    "rcpt-shared-fresh",
  );

  // In a two-chapter same-session view, del-task-b's heuristic shared orch-* must not steal chapter 0's older receipt.
  const ch0Receipt = makeReceipt({
    receipt_id: "rcpt-ch0-shared",
    run_id: "orch-shared",
    project_slug: "blacknote-v2",
    created_at: "2026-12-29T09:20:00Z",
  });
  const ch0 = {
    thread: { thread_id: "th-ch0", created_at: "2026-12-29T09:00:00Z" },
    messages: [
      { role: "user", created_at: "2026-12-29T09:00:00Z", project_slug: "blacknote-v2" },
    ],
    delegations: [
      {
        delegation_id: "del-ch0",
        zeus_thread_id: "th-ch0",
        project_slug: "blacknote-v2",
        kind: "project_hermes" as const,
        objective: "Old task",
        status: "completed" as const,
        dispatched_run_ids: ["run-align-0"],
        created_at: "2026-12-29T09:00:10Z",
        updated_at: "2026-12-29T09:20:30Z",
      },
    ],
    escalations: [],
  };
  const planTwoChapters = planChapterReceiptOwnership(
    [ch0, newChapter],
    { "blacknote-v2": [ch0Receipt] },
    2,
    {
      currentSessionId: "th-f6-session",
      matchedRunIdsByDelegation: { "del-f6": ["orch-shared"] },
    },
  );
  assert.equal(planTwoChapters.receiptByDelegationId.has("del-f6"), false);
  assert.equal(planTwoChapters.deliveryReceiptsByChapterIdx.has(1), false);
  assert.equal(planTwoChapters.unattachedReceiptsByChapterIdx.has(1), false);
  assert.deepEqual(
    (planTwoChapters.unattachedReceiptsByChapterIdx.get(0) ?? []).map((r) => r.receipt_id),
    ["rcpt-ch0-shared"],
  );
});

test("planChapterReceiptOwnership keeps late-arriving receipt of older overlapping task inline instead of promoting below newer task or user turn", () => {
  const lateReceiptA = makeReceipt({
    receipt_id: "rcpt-overlap-a",
    run_id: "run-overlap-a",
    delegation_id: "del-overlap-a",
    project_slug: "blacknote-v2",
    created_at: "2026-12-29T09:20:00Z",
  });

  // Case 1: del-overlap-b starts at 09:05:10 while del-overlap-a is still running; rcpt-overlap-a lands at 09:20:00.
  const overlappingDelegationsChapter = {
    thread: { thread_id: "th-overlap", created_at: "2026-12-29T09:00:00Z" },
    messages: [
      { role: "user", created_at: "2026-12-29T09:00:00Z", project_slug: "blacknote-v2" },
      { role: "assistant", created_at: "2026-12-29T09:00:15Z", project_slug: "blacknote-v2" },
      { role: "user", created_at: "2026-12-29T09:05:00Z", project_slug: "blacknote-v2" },
      { role: "assistant", created_at: "2026-12-29T09:05:15Z", project_slug: "blacknote-v2" },
    ],
    delegations: [
      {
        delegation_id: "del-overlap-a",
        zeus_thread_id: "th-overlap",
        project_slug: "blacknote-v2",
        kind: "project_hermes" as const,
        objective: "Task A",
        status: "completed" as const,
        dispatched_run_ids: ["run-overlap-a"],
        created_at: "2026-12-29T09:00:10Z",
        updated_at: "2026-12-29T09:20:00Z",
      },
      {
        delegation_id: "del-overlap-b",
        zeus_thread_id: "th-overlap",
        project_slug: "blacknote-v2",
        kind: "project_hermes" as const,
        objective: "Task B",
        status: "running" as const,
        dispatched_run_ids: ["run-overlap-b"],
        created_at: "2026-12-29T09:05:10Z",
        updated_at: "2026-12-29T09:05:15Z",
      },
    ],
    escalations: [],
  };

  const planOverlapDel = planChapterReceiptOwnership(
    [overlappingDelegationsChapter],
    { "blacknote-v2": [lateReceiptA] },
    2,
    { currentSessionId: "th-overlap" },
  );
  assert.equal(planOverlapDel.receiptByDelegationId.get("del-overlap-a")?.receipt_id, "rcpt-overlap-a");
  assert.equal(planOverlapDel.deliveryReceiptsByChapterIdx.size, 0);

  // Case 2: No second delegation yet, but user started a new turn at 09:18 before lateReceiptA landed at 09:20 with no post-09:20 delivery reply.
  const overlappingUserTurnChapter = {
    thread: { thread_id: "th-overlap-user", created_at: "2026-12-29T09:00:00Z" },
    messages: [
      { role: "user", created_at: "2026-12-29T09:00:00Z", project_slug: "blacknote-v2" },
      { role: "assistant", created_at: "2026-12-29T09:00:15Z", project_slug: "blacknote-v2" },
      { role: "user", created_at: "2026-12-29T09:18:00Z", project_slug: "blacknote-v2" },
      { role: "assistant", created_at: "2026-12-29T09:18:10Z", project_slug: "blacknote-v2" },
    ],
    delegations: [overlappingDelegationsChapter.delegations[0]],
    escalations: [],
  };
  const planOverlapUser = planChapterReceiptOwnership(
    [overlappingUserTurnChapter],
    { "blacknote-v2": [lateReceiptA] },
    2,
    { currentSessionId: "th-overlap-user" },
  );
  assert.equal(planOverlapUser.receiptByDelegationId.get("del-overlap-a")?.receipt_id, "rcpt-overlap-a");
  assert.equal(planOverlapUser.deliveryReceiptsByChapterIdx.size, 0);
});

test("planChapterReceiptOwnership does not let a foreign receipt starve a current-session receipt sharing delivery_group_key", () => {
  const foreignSameGroup = {
    ...makeReceipt({
      receipt_id: "rcpt-group-foreign",
      run_id: "orch-shared-group",
      delivery_group_key: "orch-shared-group",
      project_slug: "blacknote-v2",
      created_at: "2026-12-29T10:12:00Z",
    }),
    zeus_session_id: "sess-foreign",
  } as VerificationReceiptView;

  const localSameGroup = {
    ...makeReceipt({
      receipt_id: "rcpt-group-local",
      run_id: "orch-shared-group",
      delivery_group_key: "orch-shared-group",
      project_slug: "blacknote-v2",
      created_at: "2026-12-29T10:10:00Z",
    }),
    zeus_session_id: "sess-local",
  } as VerificationReceiptView;

  const chapter = {
    thread: { thread_id: "sess-local", created_at: "2026-12-29T10:00:00Z" },
    messages: [
      { role: "user", created_at: "2026-12-29T10:00:00Z", project_slug: "blacknote-v2" },
    ],
    delegations: [],
    escalations: [],
  };

  const plan = planChapterReceiptOwnership(
    [chapter],
    { "blacknote-v2": [foreignSameGroup, localSameGroup] },
    2,
    { currentSessionId: "sess-local" },
  );
  assert.deepEqual(
    (plan.unattachedReceiptsByChapterIdx.get(0) ?? []).map((r) => r.receipt_id),
    ["rcpt-group-local"],
  );
});

test("planChapterReceiptOwnership still promotes single-turn delivery receipt when user message timestamp is newer than backdated delegation", () => {
  const rcpt = makeReceipt({
    receipt_id: "rcpt-wave1b-single-turn",
    run_id: "run-wave1b-delivered",
    project_slug: "wave1b-app",
    created_at: "2026-12-27T14:15:00Z",
  });
  const chapter = {
    thread: { thread_id: "zeus-wave1b-main", created_at: "2026-12-29T10:00:00Z" },
    messages: [
      { role: "user", created_at: "2026-12-29T10:00:00.100Z", project_slug: "wave1b-app" },
      { role: "assistant", created_at: "2026-12-29T10:00:00.200Z", project_slug: "wave1b-app" },
    ],
    delegations: [
      {
        delegation_id: "del-wave1b-001",
        zeus_thread_id: "zeus-wave1b-main",
        project_slug: "wave1b-app",
        kind: "project_hermes" as const,
        objective: "Deliver wave1b-app",
        status: "completed" as const,
        dispatched_run_ids: ["run-wave1b-delivered"],
        created_at: "2026-12-29T09:46:00Z",
        updated_at: "2026-12-29T09:57:00Z",
      },
    ],
    escalations: [
      {
        escalation_id: "esc-wave1b-old-ruling",
        delegation_id: "del-wave1b-001",
        zeus_thread_id: "zeus-wave1b-main",
        run_id: "run-wave1b-delivered",
        project_slug: "wave1b-app",
        scope: "user_inbox" as const,
        category: "approval" as const,
        status: "user_resolved" as const,
        question_summary: "Confirm spec",
        ruling_payload: { post_approve_action: "handoff_hermes" },
        created_at: "2026-12-29T09:46:00Z",
        updated_at: "2026-12-29T09:47:00Z",
      },
    ],
  };

  const plan = planChapterReceiptOwnership(
    [chapter],
    { "wave1b-app": [rcpt] },
    2,
    { currentSessionId: "zeus-wave1b-main" },
  );
  assert.equal(plan.receiptByEscalationId.has("esc-wave1b-old-ruling"), false);
  assert.deepEqual(
    (plan.deliveryReceiptsByChapterIdx.get(0) ?? []).map((r) => r.receipt_id),
    ["rcpt-wave1b-single-turn"],
  );
});

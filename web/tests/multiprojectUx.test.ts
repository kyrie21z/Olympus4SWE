import assert from "node:assert/strict";
import { describe, it } from "node:test";

import type { RunProjection } from "../src/api/types.ts";
import type { EscalationView, ZeusDelegationView } from "../src/api/zeusClient.ts";
import { buildLiveStageProjectEntries } from "../src/lib/deliberationPlayback.ts";
import {
  groupEscalationsByProject,
  reconcileDockProjectFilter,
  resolveEscalationStageBadge,
} from "../src/lib/multiprojectUx.ts";

function makeEscalation(overrides: Partial<EscalationView> = {}): EscalationView {
  return {
    escalation_id: "esc-1",
    delegation_id: "del-1",
    zeus_thread_id: "zt-1",
    project_id: "proj-a",
    project_slug: "blacknote-v2",
    stage_label: null,
    hermes_thread_id: null,
    run_id: "run-a",
    gate: "spec",
    artifact_hash: "",
    pause_kind: "four_agent_spec_ruling",
    category: "approval",
    risk_tier: "medium",
    scope: "user_inbox",
    status: "awaiting_user",
    round_index: 1,
    question_summary: "Approve spec",
    raw_error: "",
    recommended_option_id: null,
    options: [],
    spec_preview: null,
    unresolved_blockers: [],
    hermes_evidence: [],
    known_limitations: [],
    residual_risk: "",
    ruling_request_id: null,
    resolution_source: null,
    grounding_refs: [],
    ruling_payload: {},
    profile_rule_suggestion: null,
    ack_at: null,
    stale_after_seconds: 300,
    created_at: "2026-12-28T00:00:00Z",
    updated_at: "2026-12-28T00:00:00Z",
    applied_at: null,
    ...overrides,
  };
}

function makeDelegation(overrides: Partial<ZeusDelegationView> = {}): ZeusDelegationView {
  return {
    delegation_id: "del-1",
    zeus_thread_id: "zt-1",
    project_id: "proj-a",
    project_slug: "blacknote-v2",
    stage_label: "Align",
    kind: "project_hermes",
    objective: "Align spec",
    status: "running",
    hermes_thread_id: null,
    dispatched_run_ids: [],
    four_agent_progress: null,
    summary: null,
    created_at: "2026-12-28T00:00:00Z",
    updated_at: "2026-12-28T00:00:00Z",
    ...overrides,
  };
}

function makeTheaterProjection(runId: string, updatedAt: string, isLive = true): RunProjection {
  return {
    run_id: runId,
    status: isLive ? "running" : "completed",
    workflow_name: "full_sdlc_tdd",
    updated_at: updatedAt,
    deliberation_theater: {
      run_id: runId,
      is_live: isLive,
      round_index: 1,
      active_phase: "debate",
      assignment_summary: "Align spec",
      seats: [],
      utterances: [],
      critique_edges: [],
    },
  } as unknown as RunProjection;
}

function makeTopologyProjection(runId: string, updatedAt: string, active = true): RunProjection {
  return {
    run_id: runId,
    status: active ? "running" : "completed",
    workflow_name: "full_sdlc_tdd",
    updated_at: updatedAt,
    dynamic_execution_graph: {
      nodes: [
        {
          id: "worker-1",
          kind: "worker",
          label: "Build API",
          status: active ? "running" : "completed",
        },
      ],
      edges: [],
    },
  } as unknown as RunProjection;
}

describe("resolveEscalationStageBadge", () => {
  it("maps Stop-Loss, Align, Clarify, and Verify cleanly", () => {
    const stopLoss = resolveEscalationStageBadge(
      makeEscalation({
        stage_label: "Stop-Loss",
        pause_kind: "verification_stop_loss",
        gate: "verify",
      }),
    );
    assert.equal(stopLoss.code, "stop_loss");
    assert.equal(stopLoss.label, "验货止损");
    assert.equal(stopLoss.tone, "error");

    const align = resolveEscalationStageBadge(
      makeEscalation({ stage_label: "Align", gate: "spec" }),
    );
    assert.equal(align.code, "align");
    assert.equal(align.label, "需求拍板");

    const clarify = resolveEscalationStageBadge(
      makeEscalation({
        stage_label: null,
        gate: null,
        pause_kind: "clarify",
        category: "clarification",
      }),
    );
    assert.equal(clarify.code, "clarify");
    assert.equal(clarify.label, "澄清");
  });
});

describe("groupEscalationsByProject", () => {
  it("keeps single-project mode quiet (isMultiProject=false)", () => {
    const res = groupEscalationsByProject([
      makeEscalation({ escalation_id: "esc-1", project_id: "proj-a", project_slug: "blacknote-v2" }),
      makeEscalation({ escalation_id: "esc-2", project_id: "proj-a", project_slug: "blacknote-v2" }),
    ]);
    assert.equal(res.isMultiProject, false);
    assert.equal(res.groups.length, 1);
    assert.equal(res.groups[0]?.count, 2);
  });

  it("groups multi-project escalations with per-project counts and stop-loss flag", () => {
    const res = groupEscalationsByProject([
      makeEscalation({
        escalation_id: "esc-a",
        project_id: "proj-a",
        project_slug: "blacknote-v2",
        stage_label: "Align",
      }),
      makeEscalation({
        escalation_id: "esc-b",
        project_id: "proj-b",
        project_slug: "api-service",
        stage_label: "Stop-Loss",
        pause_kind: "verification_stop_loss",
        gate: "verify",
      }),
    ]);
    assert.equal(res.isMultiProject, true);
    assert.equal(res.groups.length, 2);
    assert.equal(res.groups[0]?.label, "blacknote-v2");
    assert.equal(res.groups[0]?.hasStopLoss, false);
    assert.equal(res.groups[1]?.label, "api-service");
    assert.equal(res.groups[1]?.hasStopLoss, true);
  });
});

describe("buildLiveStageProjectEntries", () => {
  it("partitions theater and topology runs cleanly per project without cross-project bleed", () => {
    const entries = buildLiveStageProjectEntries({
      orderedChapters: [
        {
          delegations: [
            makeDelegation({
              delegation_id: "del-a",
              project_id: "proj-a",
              project_slug: "blacknote-v2",
              dispatched_run_ids: ["run-theater-a"],
            }),
            makeDelegation({
              delegation_id: "del-b",
              project_id: "proj-b",
              project_slug: "api-service",
              dispatched_run_ids: ["run-topo-b"],
            }),
          ],
          escalations: [],
        },
      ],
      matchedRunIdsByDelegation: {},
      projectionsByRunId: {
        "run-theater-a": makeTheaterProjection("run-theater-a", "2026-12-28T01:00:00Z", true),
        "run-topo-b": makeTopologyProjection("run-topo-b", "2026-12-28T02:00:00Z", true),
      },
    });

    assert.equal(entries.length, 2);
    // Most recently updated live project comes first.
    assert.equal(entries[0]?.projectSlug, "api-service");
    assert.equal(entries[0]?.statusLabel, "执行中");
    assert.equal(entries[0]?.selection.recommendedTab, "topology");
    assert.equal(entries[0]?.selection.theaterRunId, null);

    assert.equal(entries[1]?.projectSlug, "blacknote-v2");
    assert.equal(entries[1]?.statusLabel, "讨论中");
    assert.equal(entries[1]?.selection.recommendedTab, "theater");
    assert.equal(entries[1]?.selection.topologyRunId, null);
  });

  it("returns 1 entry for single-project chapters so switcher stays hidden", () => {
    const entries = buildLiveStageProjectEntries({
      orderedChapters: [
        {
          delegations: [
            makeDelegation({
              delegation_id: "del-a",
              project_id: "proj-a",
              project_slug: "blacknote-v2",
              dispatched_run_ids: ["run-theater-a"],
            }),
          ],
          escalations: [],
        },
      ],
      matchedRunIdsByDelegation: {},
      projectionsByRunId: {
        "run-theater-a": makeTheaterProjection("run-theater-a", "2026-12-28T01:00:00Z", true),
      },
    });
    assert.equal(entries.length, 1);
    assert.equal(entries[0]?.projectSlug, "blacknote-v2");
  });
});

describe("reconcileDockProjectFilter", () => {
  it("keeps project filter and advances to next card in project when previous card resolves", () => {
    const remaining = [
      makeEscalation({
        escalation_id: "esc-a1",
        project_id: "proj-a",
        project_slug: "blacknote-v2",
      }),
      makeEscalation({
        escalation_id: "esc-b2",
        project_id: "proj-b",
        project_slug: "api-service",
      }),
    ];
    const { groups } = groupEscalationsByProject(remaining);
    // Parent fell back to esc-a1 after esc-b1 was resolved, while user was filtered on proj-b.
    const res = reconcileDockProjectFilter({
      prevActiveEscalationId: "esc-b1",
      activeEscalationId: "esc-a1",
      selectedProjectKey: "proj-b",
      escalations: remaining,
      projectGroups: groups,
    });
    assert.equal(res.nextProjectKey, "proj-b");
    assert.equal(res.redirectEscalationId, "esc-b2");
  });

  it("resets filter to all on genuine external selection when previous card is still pending", () => {
    const pending = [
      makeEscalation({
        escalation_id: "esc-a1",
        project_id: "proj-a",
        project_slug: "blacknote-v2",
      }),
      makeEscalation({
        escalation_id: "esc-b1",
        project_id: "proj-b",
        project_slug: "api-service",
      }),
      makeEscalation({
        escalation_id: "esc-b2",
        project_id: "proj-b",
        project_slug: "api-service",
      }),
    ];
    const { groups } = groupEscalationsByProject(pending);
    const res = reconcileDockProjectFilter({
      prevActiveEscalationId: "esc-b1",
      activeEscalationId: "esc-a1",
      selectedProjectKey: "proj-b",
      escalations: pending,
      projectGroups: groups,
    });
    assert.equal(res.nextProjectKey, "all");
    assert.equal(res.redirectEscalationId, null);
  });
});

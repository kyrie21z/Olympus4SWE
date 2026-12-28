import assert from "node:assert/strict";
import test from "node:test";

import type { EscalationView } from "../src/api/zeusClient.ts";
import { classifyAnalysisStage } from "../src/lib/analysisStage.ts";
import {
  formatStopLossOption,
  isStopLossEscalation,
  parseStopLossSummary,
} from "../src/lib/stopLossCard.ts";

test("parseStopLossSummary extracts rounds, verdict, Wave 1A pipe-repro steps, and unverified items", () => {
  const esc = {
    pause_kind: "verification_stop_loss",
    round_index: 2,
    question_summary:
      "Independent verification hit the 2-round stop-loss cap (consumed 2/2 rounds, verdict=fail, 2 blocking, 1 unverified): Auth token expires silently",
    raw_error: "",
    hermes_evidence: [
      "[BLOCKING] Auth token expires silently: Refresh endpoint returned 401 | Repro: POST /api/login -> wait 5s -> GET /api/me",
      "[BLOCKING] Legacy dash repro: Stale session cache — repro: open tab -> reload",
      "[UNVERIFIED] ac-3 (Stripe webhook): Sandbox has no external Stripe endpoint",
      "Evidence artifact: verification/round-2/failure.png",
      "Consumed rounds: 2/2 (verdict=fail)",
    ],
  } as unknown as EscalationView;

  assert.equal(isStopLossEscalation(esc), true);
  const parsed = parseStopLossSummary(esc);
  assert.equal(parsed.consumedRounds, 2);
  assert.equal(parsed.maxRounds, 2);
  assert.equal(parsed.verdict, "fail");
  assert.equal(parsed.failureSummary, "Auth token expires silently");
  assert.equal(parsed.blockingFindings.length, 2);
  assert.equal(parsed.blockingFindings[0]?.title, "Auth token expires silently");
  assert.equal(parsed.blockingFindings[0]?.detail, "Refresh endpoint returned 401");
  assert.deepEqual(parsed.blockingFindings[0]?.reproSteps, [
    "POST /api/login",
    "wait 5s",
    "GET /api/me",
  ]);
  assert.deepEqual(parsed.blockingFindings[1]?.reproSteps, ["open tab", "reload"]);
  assert.equal(parsed.unverifiedItems.length, 1);
  assert.equal(parsed.unverifiedItems[0]?.label, "ac-3 (Stripe webhook)");
  assert.deepEqual(parsed.otherEvidence, ["Evidence artifact: verification/round-2/failure.png"]);
});

test("classifyAnalysisStage attributes hermes_verifier and dynamic roles without Unclassified", () => {
  assert.equal(classifyAnalysisStage("hermes_verifier", "round_2"), "Argus 独立验货");
  assert.equal(classifyAnalysisStage("hermes_worker", "verifier"), "Argus 独立验货");
  assert.equal(classifyAnalysisStage("hermes_worker", "builder"), "Hephaestus 编码工兵");
  assert.equal(classifyAnalysisStage("hermes", undefined), "Hermes 编排总管");
  assert.equal(classifyAnalysisStage("zeus", undefined), "Zeus 派单/裁决");
});

test("formatStopLossOption removes raw option_id and bilingual duplication in zh and en", () => {
  const unlockOpt = {
    option_id: "unlock_extra_round",
    label: "解锁再修 1 轮 (Unlock 1 extra remediation round)",
    summary:
      "Unlock one additional builder fix + independent verification round focused strictly on the remaining blocking defects.",
    failure_cost: "Consumes additional token/time budget and may still fail.",
  };

  const zh = formatStopLossOption(unlockOpt, "zh-CN");
  assert.equal(zh.label, "解锁再修 1 轮");
  assert.ok(!zh.label.includes("unlock_extra_round"));
  assert.ok(zh.summary.includes("额外 1 轮"));
  assert.ok(zh.failureCost.includes("Token"));

  const en = formatStopLossOption(unlockOpt, "en-US");
  assert.equal(en.label, "Unlock 1 extra remediation round");
  assert.ok(!en.label.includes("unlock_extra_round"));

  const prefixed = formatStopLossOption(
    {
      option_id: "abort_delivery",
      label: "abort_delivery: 终止本次交付 (Abort delivery & keep workspace unpromoted)",
      summary: "Halt retries and keep changes unpromoted.",
      failure_cost: "Task remains incomplete until manually redesigned.",
    },
    "zh-CN",
  );
  assert.equal(prefixed.label, "终止本次交付");
  assert.ok(!prefixed.label.includes("abort_delivery"));
});

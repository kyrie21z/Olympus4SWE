import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { mergeEscalationDiscussionDraft } from "../src/lib/escalationDisplay.ts";

describe("mergeEscalationDiscussionDraft", () => {
  const prefill =
    "关于 demo-app 待裁决项 esc-123456（当前选项都不满意），我想继续讨论：";

  it("fills composer when draft is empty or whitespace-only", () => {
    assert.equal(mergeEscalationDiscussionDraft("", "esc-123456", prefill), prefill);
    assert.equal(mergeEscalationDiscussionDraft("   \n ", "esc-123456", prefill), prefill);
  });

  it("preserves existing user draft by appending reference on a new line", () => {
    const existing = "先别急着上线，我还有个合规前提";
    assert.equal(
      mergeEscalationDiscussionDraft(existing, "esc-123456", prefill),
      `${existing}\n${prefill}`,
    );
  });

  it("does not duplicate reference if escalation id is already present", () => {
    const existing = "关于 esc-123456 我倾向于折中方案";
    assert.equal(
      mergeEscalationDiscussionDraft(existing, "esc-123456", prefill),
      existing,
    );
  });

  it("preserves trailing space in English prefill so caret lands after space", () => {
    const enPrefill =
      "Regarding demo-app escalation esc-123456 (none of the current options fit), I'd like to discuss further: ";
    assert.equal(mergeEscalationDiscussionDraft("", "esc-123456", enPrefill), enPrefill);
  });
});

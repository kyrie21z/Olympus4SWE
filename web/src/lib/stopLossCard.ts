import type { EscalationView, SymmetricOptionView } from "../api/zeusClient";

export interface StopLossBlockingFinding {
  title: string;
  detail: string;
  reproSteps: string[];
}

export interface StopLossUnverifiedItem {
  label: string;
  reason: string;
}

export interface StopLossSummary {
  consumedRounds: number;
  maxRounds: number;
  verdict: "fail" | "partial" | "unverified_only";
  failureSummary: string;
  blockingFindings: StopLossBlockingFinding[];
  unverifiedItems: StopLossUnverifiedItem[];
  otherEvidence: string[];
}

const STOP_LOSS_KNOWN_OPTION_COPY: Record<
  string,
  {
    zhLabel: string;
    enLabel: string;
    zhSummary: string;
    zhFailureCost: string;
  }
> = {
  unlock_extra_round: {
    zhLabel: "解锁再修 1 轮",
    enLabel: "Unlock 1 extra remediation round",
    zhSummary: "授权额外 1 轮修复与 Argus 独立验货，严格聚焦当前未通过的红牌阻断项。",
    zhFailureCost: "将消耗额外的 Token 与时间预算，且该轮验货仍可能失败。",
  },
  takeover_or_pause: {
    zhLabel: "暂停并保留现场人工接管",
    enLabel: "Pause & preserve workspace for human takeover",
    zhSummary: "冻结当前隔离工作区与验货证据包，便于人工排查现场后继续或接管收尾。",
    zhFailureCost: "需要人工投入时间检视产物并手动恢复或接管。",
  },
  abort_delivery: {
    zhLabel: "终止本次交付",
    enLabel: "Abort delivery & keep workspace unpromoted",
    zhSummary: "停止自动重试，未通过验货的改动不合入主工作区。",
    zhFailureCost: "当前任务保持未交付状态，需重新规划后再启动。",
  },
};

const DEFAULT_EN_OPTION_SUMMARIES = new Set([
  "unlock one additional builder fix + independent verification round focused strictly on the remaining blocking defects.",
  "unlock one additional builder fix + independent verification round.",
  "freeze the current worktree and evidence bundle so a human engineer can inspect artifacts and finish or override manually.",
  "freeze the current workspace and artifacts for manual inspection.",
  "halt automated retries and discard/hold unverified changes without promoting them into the main checkout.",
  "halt retries and keep changes unpromoted.",
]);

const DEFAULT_EN_FAILURE_COSTS = new Set([
  "consumes additional token/time budget and may still fail.",
  "requires manual engineering time to inspect and resume.",
  "requires manual engineering time.",
  "task remains incomplete until manually redesigned.",
]);

export function isStopLossEscalation(
  escalation: Pick<EscalationView, "pause_kind"> | null | undefined,
): boolean {
  return (escalation?.pause_kind ?? "").trim().toLowerCase() === "verification_stop_loss";
}

function splitReproSteps(raw: string): string[] {
  const cleaned = raw.trim();
  if (!cleaned) return [];
  const parts = cleaned
    .split(/\s*(?:->|→|\n|\|)\s*/)
    .map((s) => s.trim())
    .filter(Boolean);
  return parts.length > 0 ? parts : [cleaned];
}

export function parseStopLossSummary(
  escalation: Pick<
    EscalationView,
    "question_summary" | "round_index" | "hermes_evidence" | "raw_error"
  >,
): StopLossSummary {
  const q = (escalation.question_summary ?? "").trim();
  const evidence = escalation.hermes_evidence ?? [];

  let consumedRounds = Math.max(1, Number(escalation.round_index || 0) || 2);
  let maxRounds = 2;
  let verdict: StopLossSummary["verdict"] = "fail";

  const roundSources = [q, ...evidence];
  for (const src of roundSources) {
    const roundMatch = src.match(/(?:consumed\s+|rounds?:\s*)(\d+)\s*\/\s*(\d+)/i);
    if (roundMatch) {
      consumedRounds = Math.max(1, Number(roundMatch[1]));
      maxRounds = Math.max(consumedRounds, Number(roundMatch[2]));
      break;
    }
  }
  const capMatch = q.match(/(\d+)-round\s+stop-loss/i);
  if (capMatch) {
    maxRounds = Math.max(maxRounds, Number(capMatch[1]));
  }

  for (const src of roundSources) {
    const verdictMatch = src.match(/verdict\s*=\s*(fail|partial|unverified_only)/i);
    if (verdictMatch) {
      verdict = verdictMatch[1].toLowerCase() as StopLossSummary["verdict"];
      break;
    }
  }

  // Extract concise failure summary after "): " in the standard stop-loss summary string.
  let failureSummary = "";
  const colonIdx = q.indexOf("): ");
  if (colonIdx !== -1) {
    failureSummary = q.slice(colonIdx + 3).trim();
  } else if (q && !/^independent verification hit/i.test(q)) {
    failureSummary = q;
  }

  const blockingFindings: StopLossBlockingFinding[] = [];
  const unverifiedItems: StopLossUnverifiedItem[] = [];
  const otherEvidence: string[] = [];

  for (const rawLine of evidence) {
    const line = String(rawLine ?? "").trim();
    if (!line) continue;
    if (/^\[BLOCKING\]/i.test(line)) {
      const body = line.replace(/^\[BLOCKING\]\s*/i, "").trim();
      const reproSplit = body.split(/\s*(?:\||[—–-]{1,2})\s*repro:\s*/i);
      const mainPart = (reproSplit[0] ?? "").trim();
      const reproRaw = (reproSplit[1] ?? "").trim();
      const sepIdx = mainPart.indexOf(": ");
      const title = sepIdx !== -1 ? mainPart.slice(0, sepIdx).trim() : mainPart;
      const detail = sepIdx !== -1 ? mainPart.slice(sepIdx + 2).trim() : "";
      blockingFindings.push({
        title: title || mainPart,
        detail,
        reproSteps: splitReproSteps(reproRaw),
      });
    } else if (/^\[UNVERIFIED\]/i.test(line)) {
      const body = line.replace(/^\[UNVERIFIED\]\s*/i, "").trim();
      const sepIdx = body.indexOf(": ");
      unverifiedItems.push({
        label: sepIdx !== -1 ? body.slice(0, sepIdx).trim() : body,
        reason: sepIdx !== -1 ? body.slice(sepIdx + 2).trim() : "",
      });
    } else if (!/^Consumed rounds:/i.test(line)) {
      otherEvidence.push(line);
    }
  }

  if (!failureSummary) {
    if (blockingFindings.length > 0) {
      failureSummary = blockingFindings.map((f) => f.title).join("；");
    } else if (unverifiedItems.length > 0) {
      failureSummary = unverifiedItems.map((u) => u.label).join("；");
    } else if ((escalation.raw_error ?? "").trim()) {
      failureSummary = escalation.raw_error.trim().split("\n")[0] ?? "";
    }
  }

  return {
    consumedRounds,
    maxRounds,
    verdict,
    failureSummary,
    blockingFindings,
    unverifiedItems,
    otherEvidence,
  };
}

export function formatStopLossOption(
  opt: Pick<SymmetricOptionView, "option_id" | "label" | "summary" | "failure_cost">,
  locale: string,
): { label: string; summary: string; failureCost: string } {
  const isZh = locale.toLowerCase().startsWith("zh");
  const known = STOP_LOSS_KNOWN_OPTION_COPY[opt.option_id];
  const rawLabel = (opt.label ?? "").trim();
  const rawSummary = (opt.summary ?? "").trim();
  const rawCost = (opt.failure_cost ?? "").trim();

  // Strip any leading raw option_id prefix (e.g. "unlock_extra_round: ...")
  const cleanedLabel = rawLabel.replace(
    new RegExp(`^${opt.option_id.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\s*[:：-]\\s*`, "i"),
    "",
  );

  let label = cleanedLabel;
  if (known) {
    // Prefer single-language crisp label over bilingual parenthetical dumps
    const isBilingualDefault =
      cleanedLabel.includes("(") && cleanedLabel.includes(")") &&
      (cleanedLabel.includes(known.zhLabel.slice(0, 4)) ||
        cleanedLabel.toLowerCase().includes(known.enLabel.slice(0, 10).toLowerCase()));
    if (!cleanedLabel || cleanedLabel === opt.option_id || isBilingualDefault) {
      label = isZh ? known.zhLabel : known.enLabel;
    }
  }

  let summary = rawSummary;
  if (known && isZh && (!rawSummary || DEFAULT_EN_OPTION_SUMMARIES.has(rawSummary.toLowerCase()))) {
    summary = known.zhSummary;
  }

  let failureCost = rawCost;
  if (known && isZh && DEFAULT_EN_FAILURE_COSTS.has(rawCost.toLowerCase())) {
    failureCost = known.zhFailureCost;
  }

  return { label: label || rawLabel, summary, failureCost };
}

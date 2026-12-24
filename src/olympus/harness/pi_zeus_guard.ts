/**
 * Olympus4SWE Pi host-execution deterministic guard for Zeus.
 *
 * Delegates all risk classification (Tier A allow / Tier B confirm / Tier C deny)
 * and secret redaction to Olympus's pure Python policy engine via the per-turn
 * authenticated localhost bridge (`OLYMPUS_ZEUS_POLICY_URL`).
 *
 * - `tool_call`: intercepts Pi's built-in `bash`, `write`, `edit`, `read` calls.
 *   Tier C is hard-denied; Tier B blocks with an actionable instruction to call
 *   MCP tool `request_user_confirmation` (which pops the Web confirmation card
 *   and unlocks that exact action hash once upon user approval).
 * - `tool_result`: scrubs API keys, `.env` credentials, and PEM blocks from
 *   native tool outputs before Pi's LLM context or session log sees them.
 */
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const POLICY_BASE_URL = (process.env.OLYMPUS_ZEUS_POLICY_URL ?? "").replace(/\/+$/, "");
const POLICY_TOKEN = process.env.OLYMPUS_ZEUS_POLICY_TOKEN ?? "";

const GUARDED_NATIVE_TOOLS = new Set([
  "bash",
  "powershell",
  "pwsh",
  "write",
  "edit",
  "read",
  "grep",
]);
const REDACTED_NATIVE_TOOLS = new Set([
  "bash",
  "powershell",
  "pwsh",
  "read",
  "grep",
  "find",
  "ls",
]);

interface PolicyVerdict {
  decision: "allow" | "confirm" | "deny";
  category: string;
  reason: string;
  action_hash: string;
  summary: string;
}

async function postJson<T>(
  path: string,
  payload: Record<string, unknown>,
  signal?: AbortSignal,
): Promise<T | null> {
  if (!POLICY_BASE_URL || !POLICY_TOKEN) {
    return null;
  }
  const resp = await fetch(`${POLICY_BASE_URL}${path}`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${POLICY_TOKEN}`,
    },
    body: JSON.stringify(payload),
    signal,
  });
  if (!resp.ok) {
    throw new Error(`Olympus policy endpoint ${path} returned HTTP ${resp.status}`);
  }
  return (await resp.json()) as T;
}

export default function (pi: ExtensionAPI) {
  pi.on("tool_call", async (event, ctx) => {
    const toolName = String(event.toolName ?? "").toLowerCase();
    // Never intercept MCP tools (including request_user_confirmation itself).
    if (!GUARDED_NATIVE_TOOLS.has(toolName)) {
      return;
    }

    const input =
      event.input && typeof event.input === "object"
        ? (event.input as Record<string, unknown>)
        : {};
    try {
      const verdict = await postJson<PolicyVerdict>(
        "/policy/check",
        {
          tool_name: toolName,
          arguments: input,
          cwd: process.cwd(),
          consume_approval: true,
        },
        ctx?.signal,
      );
      if (!verdict) {
        return {
          block: true,
          reason:
            "Olympus host guard misconfigured (missing policy bridge env); refusing unguarded host execution.",
        };
      }
      if (verdict.decision === "deny") {
        return {
          block: true,
          reason: `Olympus host policy hard-denied (${verdict.category}): ${verdict.reason}`,
        };
      }
      if (verdict.decision === "confirm") {
        return {
          block: true,
          reason:
            `High-risk host action requires user confirmation (${verdict.category}): ${verdict.reason} ` +
            `Call MCP tool \`request_user_confirmation\` with action_hash="${verdict.action_hash}", ` +
            `tool_name="${toolName}", action_summary, and risk_reason (plus the exact command/path). ` +
            `Wait for user approval, then retry this exact call once approved.`,
        };
      }
    } catch (err) {
      return {
        block: true,
        reason: `Olympus host guard fail-closed: ${err instanceof Error ? err.message : String(err)}`,
      };
    }
  });

  pi.on("tool_result", async (event, ctx) => {
    const toolName = String(event.toolName ?? "").toLowerCase();
    if (!REDACTED_NATIVE_TOOLS.has(toolName)) {
      return;
    }
    const content = Array.isArray(event.content) ? event.content : null;
    if (!content || content.length === 0) {
      return;
    }

    let changed = false;
    const nextContent = [];
    for (const block of content) {
      if (
        block &&
        typeof block === "object" &&
        (block as { type?: unknown }).type === "text" &&
        typeof (block as { text?: unknown }).text === "string"
      ) {
        const rawText = (block as { text: string }).text;
        try {
          const res = await postJson<{ text: string }>(
            "/policy/redact",
            { text: rawText },
            ctx?.signal,
          );
          if (res && typeof res.text === "string" && res.text !== rawText) {
            changed = true;
            nextContent.push({ ...block, text: res.text });
            continue;
          }
        } catch {
          // If redaction bridge fails on a read/bash output, fail safe by redacting raw body.
          changed = true;
          nextContent.push({
            ...block,
            text: "[REDACTED: Olympus redaction bridge unavailable]",
          });
          continue;
        }
      }
      nextContent.push(block);
    }

    if (changed) {
      return { content: nextContent };
    }
  });
}

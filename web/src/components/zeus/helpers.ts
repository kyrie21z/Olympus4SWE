import type {
  ZeusDelegationView,
  ZeusMessageView,
  ZeusThreadDetailResponse,
  ZeusThreadSummary,
} from "../../api/zeusClient";
import type { TimelineItem } from "./types";

export const MESSAGE_NAV_HIGHLIGHT_MS = 1200;
export const INITIAL_CONTINUOUS_CHAPTERS = 3;
export const PASTED_TEXT_PREVIEW_CHAR_LIMIT = 120_000;
export const MAX_COMPOSER_ATTACHMENTS = 6;
export const MAX_COMPOSER_ATTACHMENT_BYTES = 10 * 1024 * 1024;

export function isCaretOnFirstLine(el: HTMLTextAreaElement): boolean {
  if (el.selectionStart !== el.selectionEnd) return false;
  return !el.value.slice(0, el.selectionStart).includes("\n");
}

export function isCaretOnLastLine(el: HTMLTextAreaElement): boolean {
  if (el.selectionStart !== el.selectionEnd) return false;
  return !el.value.slice(el.selectionEnd).includes("\n");
}

export function formatAttachmentBytes(bytes?: number): string {
  if (!bytes || bytes <= 0) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function makeLocalAttachmentId(): string {
  return `att-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
}

function resolveToolCallName(call: Record<string, unknown>): string {
  for (const key of ["tool", "name", "tool_name"]) {
    const val = call[key];
    if (typeof val === "string" && val.trim()) {
      return val.trim();
    }
  }
  return "tool";
}

export function nyxProvenanceForMessage(msg: ZeusMessageView): "recall" | "update" | null {
  const calls = msg.tool_calls || [];
  let hasRecall = false;
  let hasUpdate = false;
  for (const call of calls) {
    const name = resolveToolCallName(call);
    if (name === "recall_memory") hasRecall = true;
    if (name === "update_global_context") hasUpdate = true;
  }
  if (hasUpdate) return "update";
  if (hasRecall) return "recall";
  return null;
}

export function delegationTone(status: ZeusDelegationView["status"]): "ok" | "warn" | "bad" | "muted" {
  if (status === "awaiting_human" || status === "paused") return "warn";
  if (status === "running" || status === "dispatched" || status === "completed") return "ok";
  if (status === "failed") return "bad";
  return "muted";
}

export function formatChapterDate(iso: string | undefined): string {
  if (!iso) return "";
  try {
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return iso.slice(0, 10);
    const m = String(dt.getMonth() + 1).padStart(2, "0");
    const d = String(dt.getDate()).padStart(2, "0");
    return `${m}-${d}`;
  } catch {
    return iso.slice(0, 10);
  }
}

export function chapterDisplayTitle(
  chapter: ZeusThreadDetailResponse,
  fallbackLabel: string,
): string {
  const raw = chapter.thread.title.trim();
  if (raw && raw.toLowerCase() !== "zeus") return raw;
  const firstUser = chapter.messages.find((m) => m.role === "user");
  if (firstUser) {
    const clean = firstUser.content.trim().replace(/\s+/g, " ");
    if (clean) return clean.length > 36 ? `${clean.slice(0, 35)}…` : clean;
  }
  return fallbackLabel;
}

export function sortChaptersByHeadPriority(list: ZeusThreadSummary[]): ZeusThreadSummary[] {
  return [...list].sort((a, b) => {
    const pinnedDiff = Number(Boolean(b.pinned)) - Number(Boolean(a.pinned));
    if (pinnedDiff !== 0) return pinnedDiff;
    const createdCmp = b.created_at.localeCompare(a.created_at);
    if (createdCmp !== 0) return createdCmp;
    return b.updated_at.localeCompare(a.updated_at);
  });
}

export function orderContinuousChapters(picked: ZeusThreadSummary[], headId: string | null): string[] {
  const ordered = [...picked].sort((a, b) => {
    const aIsHead = headId !== null && a.thread_id === headId;
    const bIsHead = headId !== null && b.thread_id === headId;
    if (aIsHead !== bIsHead) return aIsHead ? 1 : -1;
    const createdCmp = a.created_at.localeCompare(b.created_at);
    return createdCmp !== 0 ? createdCmp : a.thread_id.localeCompare(b.thread_id);
  });
  return ordered.map((th) => th.thread_id);
}

export function buildTimeline(detail: ZeusThreadDetailResponse): TimelineItem[] {
  const items: TimelineItem[] = [];
  for (const msg of detail.messages) {
    items.push({
      kind: "message",
      sortKey: msg.created_at,
      rank: msg.role === "user" ? 1 : 2,
      data: msg,
    });
  }
  for (const del of detail.delegations) {
    items.push({
      kind: "delegation",
      sortKey: del.created_at,
      rank: 3,
      data: del,
    });
  }
  for (const esc of detail.escalations) {
    items.push({
      kind: "escalation",
      sortKey: esc.created_at,
      rank: 4,
      data: esc,
    });
  }
  for (const dig of detail.digests ?? []) {
    items.push({
      kind: "digest",
      sortKey: dig.last_message_at || dig.created_at,
      rank: 5,
      data: dig,
    });
  }
  items.sort((a, b) => {
    const cmp = a.sortKey.localeCompare(b.sortKey);
    return cmp !== 0 ? cmp : a.rank - b.rank;
  });
  return items;
}

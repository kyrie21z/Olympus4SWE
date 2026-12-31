import type { components } from "./schema";
import { ApiError } from "./client";
import { activeLocale } from "../i18n/locale";
import { tr } from "../i18n/translate";

type Schemas = components["schemas"];

export type ZeusThreadSummary = Schemas["ZeusThreadSummary"];
export type ZeusThreadListResponse = Schemas["ZeusThreadListResponse"];
export type ZeusThreadResponse = Schemas["ZeusThreadResponse"];
export type ZeusThreadDetailResponse = Schemas["ZeusThreadDetailResponse"];
export type ZeusMessageView = Schemas["ZeusMessageView"];
export type ZeusAttachmentView = Schemas["ZeusAttachmentView"];
export type ZeusAttachmentRef = Schemas["ZeusAttachmentRef"];
export type ZeusAttachmentUploadResponse = Schemas["ZeusAttachmentUploadResponse"];
export type ZeusDigestView = Schemas["ZeusDigestView"];
export type ZeusDigestListResponse = Schemas["ZeusDigestListResponse"];
export type ZeusDigestResponse = Schemas["ZeusDigestResponse"];
export type ZeusDelegationView = Schemas["ZeusDelegationView"];
export type ZeusTurnStatus = Schemas["ZeusTurnStatus"];
export type ZeusQueuedMessageView = Schemas["ZeusQueuedMessageView"];
export type ZeusTurnAcceptedResponse = Schemas["ZeusTurnAcceptedResponse"];
export type ZeusTurnStatusResponse = Schemas["ZeusTurnStatusResponse"];
export type SteerZeusThreadRequest = Schemas["SteerZeusThreadRequest"];
export type ZeusSteerResponse = Schemas["ZeusSteerResponse"];
export type CancelZeusTurnRequest = Schemas["CancelZeusTurnRequest"];
export type ZeusProjectRunSummary = Schemas["ZeusProjectRunSummary"];
export type ZeusProjectIconView = Schemas["ZeusProjectIconView"];
export type UpdateProjectIconRequest = Schemas["UpdateProjectIconRequest"];
export type ProjectIconPresetName = NonNullable<ZeusProjectIconView["preset_name"]>;
export type ProjectIconColor = NonNullable<ZeusProjectIconView["preset_color"]>;
export type ZeusProjectView = Schemas["ZeusProjectView"];
export type ZeusProjectListResponse = Schemas["ZeusProjectListResponse"];
export type ZeusProjectResponse = Schemas["ZeusProjectResponse"];
export type ZeusProjectMessagesResponse = Schemas["ZeusProjectMessagesResponse"];
export type UpdateProjectAliasesRequest = Schemas["UpdateProjectAliasesRequest"];
export type RenameProjectRequest = Schemas["RenameProjectRequest"];
export type ArchiveProjectRequest = Schemas["ArchiveProjectRequest"];
export type ZeusRuntimeConfig = Schemas["ZeusRuntimeConfig"];
export type UpdateZeusRuntimeConfigRequest = Schemas["UpdateZeusRuntimeConfigRequest"];
export type ZeusRuntimeConfigResponse = Schemas["ZeusRuntimeConfigResponse"];
export type ZeusDriverStatus = Schemas["ZeusDriverStatus"];
export type ZeusBudgetSummary = Schemas["ZeusBudgetSummary"];
export type ZeusEngineStatusResponse = Schemas["ZeusEngineStatusResponse"];
export type ZeusStreamSnapshot = Schemas["ZeusStreamSnapshot"];
export type CreateZeusThreadRequest = Schemas["CreateZeusThreadRequest"];
export type UpdateZeusThreadRequest = Schemas["UpdateZeusThreadRequest"];
export type ZeusHandoffRequest = Schemas["ZeusHandoffRequest"];
export type SendZeusMessageRequest = Schemas["SendZeusMessageRequest"];
export type ZeusSideChatMessage = Schemas["ZeusSideChatMessage"];
export type ZeusSideChatRequest = Schemas["ZeusSideChatRequest"];
export type ZeusSideChatResponse = Schemas["ZeusSideChatResponse"];
export type ProjectGitDiffFileView = Schemas["ProjectGitDiffFileView"];
export type ProjectGitDiffResponse = Schemas["ProjectGitDiffResponse"];

export type SymmetricOptionView = Schemas["SymmetricOptionView"];
export type FourAgentAcceptanceItemPreview = Schemas["FourAgentAcceptanceItemPreview"];
export type FourAgentForkOptionPreview = Schemas["FourAgentForkOptionPreview"];
export type FourAgentForkPreview = Schemas["FourAgentForkPreview"];
export type FourAgentSpecPreview = Schemas["FourAgentSpecPreview"];
export type FourAgentProgressSnapshot = Schemas["FourAgentProgressSnapshot"];
export type EscalationView = Schemas["EscalationView"];
export type EscalationListResponse = Schemas["EscalationListResponse"];
export type EscalationResponse = Schemas["EscalationResponse"];
export type EscalationResolveResponse = Schemas["EscalationResolveResponse"];
export type EscalationOverrideResponse = Schemas["EscalationOverrideResponse"];
export type ResolveEscalationRequest = Omit<
  Schemas["ResolveEscalationRequest"],
  "accept_risk" | "risk_reason"
> & {
  accept_risk?: boolean;
  risk_reason?: string;
};
export type PostApproveAction = NonNullable<ResolveEscalationRequest["post_approve_action"]>;
export type OverrideEscalationRequest = Schemas["OverrideEscalationRequest"];

export type NyxContextStatusResponse = Schemas["NyxContextStatusResponse"];
export type NyxDocSummary = Schemas["NyxDocSummary"];
export type NyxDocListResponse = Schemas["NyxDocListResponse"];
export type NyxDocResponse = Schemas["NyxDocResponse"];
export type NyxDreamReportSummary = Schemas["NyxDreamReportSummary"];
export type NyxOverrideEntryView = Schemas["NyxOverrideEntryView"];
export type NyxOverridesResponse = Schemas["NyxOverridesResponse"];
export type NyxSearchHitView = Schemas["NyxSearchHitView"];
export type NyxSearchRequest = Schemas["NyxSearchRequest"];
export type NyxSearchResponse = Schemas["NyxSearchResponse"];
export type NyxVerifySummary = Schemas["NyxVerifySummary"];
export type UpdateProfileRequest = Schemas["UpdateProfileRequest"];
export type UpdateNyxProjectRequest = Schemas["UpdateNyxProjectRequest"];
export type UpsertNyxLessonRequest = Schemas["UpsertNyxLessonRequest"];

export type VerificationArtifactItem = Schemas["VerificationArtifactItem"];
export type VerificationCriterionSummary = Schemas["VerificationCriterionSummary"];
export type VerificationFindingSummary = Schemas["VerificationFindingSummary"];
export type VerificationReceiptItemSummary = Schemas["VerificationReceiptItemSummary"];
export type VerificationReceiptView = Schemas["VerificationReceiptView"];
export type VerificationReceiptsResponse = Schemas["VerificationReceiptsResponse"];
export type UnresolvedBlockerInfo = Schemas["UnresolvedBlockerInfo"];

export const zeusStreamUrl = (): string => "/api/zeus/stream";

async function parseResponse<T>(response: Response, fallbackError: string): Promise<T> {
  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  if (!response.ok) {
    const obj = body && typeof body === "object" ? (body as Record<string, unknown>) : null;
    const message =
      obj && typeof obj.error === "string"
        ? obj.error
        : obj && typeof obj.detail === "string"
          ? obj.detail
          : fallbackError;
    const errorCode = obj && typeof obj.error_code === "string" ? obj.error_code : null;
    const unresolvedBlockers =
      obj && Array.isArray(obj.unresolved_blockers)
        ? (obj.unresolved_blockers as UnresolvedBlockerInfo[])
        : [];
    throw new ApiError(message, response.status, { errorCode, unresolvedBlockers });
  }
  return body as T;
}

// ── Zeus Threads & Turns ────────────────────────────────────────────────

export async function listZeusThreads(): Promise<ZeusThreadListResponse> {
  const res = await fetch("/api/zeus/threads", { cache: "no-store" });
  return parseResponse<ZeusThreadListResponse>(res, tr("加载 Zeus 对话列表失败"));
}

export async function createZeusThread(
  body: Partial<CreateZeusThreadRequest> = {},
): Promise<ZeusThreadResponse> {
  const res = await fetch("/api/zeus/threads", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return parseResponse<ZeusThreadResponse>(res, tr("创建 Zeus 对话失败"));
}

export async function getZeusThread(threadId: string): Promise<ZeusThreadDetailResponse> {
  const res = await fetch(`/api/zeus/threads/${encodeURIComponent(threadId)}`, {
    cache: "no-store",
  });
  return parseResponse<ZeusThreadDetailResponse>(res, tr("加载 Zeus 对话详情失败"));
}

export async function renameZeusThread(
  threadId: string,
  title: string,
): Promise<ZeusThreadResponse> {
  const res = await fetch(`/api/zeus/threads/${encodeURIComponent(threadId)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title } satisfies UpdateZeusThreadRequest),
  });
  return parseResponse<ZeusThreadResponse>(res, tr("重命名章节失败"));
}

export async function handoffZeusThread(
  threadId: string,
  body: Partial<ZeusHandoffRequest> = {},
): Promise<ZeusThreadResponse> {
  const res = await fetch(`/api/zeus/threads/${encodeURIComponent(threadId)}/handoff`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return parseResponse<ZeusThreadResponse>(res, tr("执行阶段交接失败"));
}

export async function distillZeusThread(threadId: string): Promise<ZeusDigestResponse> {
  const res = await fetch(`/api/zeus/threads/${encodeURIComponent(threadId)}/distill`, {
    method: "POST",
  });
  return parseResponse<ZeusDigestResponse>(res, tr("提炼当前对话要点失败"));
}

export async function getZeusProjectMessages(
  slug: string,
  limit = 40,
): Promise<ZeusProjectMessagesResponse> {
  const res = await fetch(
    `/api/zeus/projects/${encodeURIComponent(slug)}/messages?limit=${encodeURIComponent(String(limit))}`,
    { cache: "no-store" },
  );
  return parseResponse<ZeusProjectMessagesResponse>(res, tr("加载同项目历史问答失败"));
}

export async function updateZeusProjectAliases(
  slug: string,
  aliases: string[],
): Promise<ZeusProjectResponse> {
  const res = await fetch(`/api/zeus/projects/${encodeURIComponent(slug)}/aliases`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ aliases } satisfies UpdateProjectAliasesRequest),
  });
  return parseResponse<ZeusProjectResponse>(res, tr("更新项目口语别名失败"));
}

export async function renameZeusProject(
  slug: string,
  name: string,
  options?: { keepOldAlias?: boolean },
): Promise<ZeusProjectResponse> {
  const body: RenameProjectRequest = {
    name,
    keep_old_alias: options?.keepOldAlias ?? true,
  };
  const res = await fetch(`/api/zeus/projects/${encodeURIComponent(slug)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return parseResponse<ZeusProjectResponse>(res, tr("重命名项目失败"));
}

export async function archiveZeusProject(
  slug: string,
  options?: { force?: boolean },
): Promise<ZeusProjectResponse> {
  const body: ArchiveProjectRequest = {
    force: options?.force ?? false,
  };
  const res = await fetch(`/api/zeus/projects/${encodeURIComponent(slug)}/archive`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return parseResponse<ZeusProjectResponse>(res, tr("归档项目失败"));
}

export async function unarchiveZeusProject(slug: string): Promise<ZeusProjectResponse> {
  const res = await fetch(`/api/zeus/projects/${encodeURIComponent(slug)}/unarchive`, {
    method: "POST",
  });
  return parseResponse<ZeusProjectResponse>(res, tr("恢复项目失败"));
}

export async function updateZeusProjectIcon(
  slug: string,
  body: UpdateProjectIconRequest,
): Promise<ZeusProjectResponse> {
  const res = await fetch(`/api/zeus/projects/${encodeURIComponent(slug)}/icon`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return parseResponse<ZeusProjectResponse>(res, tr("更新项目图标失败"));
}

export async function uploadZeusProjectIcon(
  slug: string,
  file: File,
): Promise<ZeusProjectResponse> {
  const form = new FormData();
  form.append("file", file, file.name);
  const res = await fetch(`/api/zeus/projects/${encodeURIComponent(slug)}/icon/upload`, {
    method: "POST",
    body: form,
  });
  return parseResponse<ZeusProjectResponse>(res, tr("上传项目图标失败"));
}

export async function deleteZeusProjectIcon(slug: string): Promise<ZeusProjectResponse> {
  const res = await fetch(`/api/zeus/projects/${encodeURIComponent(slug)}/icon`, {
    method: "DELETE",
  });
  return parseResponse<ZeusProjectResponse>(res, tr("恢复默认项目图标失败"));
}

export async function listZeusDigests(
  threadId?: string,
  limit = 12,
): Promise<ZeusDigestListResponse> {
  const qs = new URLSearchParams({ limit: String(limit) });
  if (threadId) qs.set("thread_id", threadId);
  const res = await fetch(`/api/zeus/digests?${qs.toString()}`, { cache: "no-store" });
  return parseResponse<ZeusDigestListResponse>(res, tr("加载对话要点失败"));
}

export async function getZeusRuntimeConfig(): Promise<ZeusRuntimeConfigResponse> {
  const res = await fetch("/api/zeus/runtime-config", { cache: "no-store" });
  return parseResponse<ZeusRuntimeConfigResponse>(res, tr("加载智能路由配置失败"));
}

export async function updateZeusRuntimeConfig(
  body: Partial<UpdateZeusRuntimeConfigRequest>,
): Promise<ZeusRuntimeConfigResponse> {
  const res = await fetch("/api/zeus/runtime-config", {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return parseResponse<ZeusRuntimeConfigResponse>(res, tr("保存智能路由配置失败"));
}

export async function uploadZeusAttachment(
  file: File,
): Promise<ZeusAttachmentUploadResponse> {
  const filename = file.name?.trim() || "pasted-image.png";
  const res = await fetch("/api/zeus/attachments", {
    method: "POST",
    headers: {
      "Content-Type": file.type || "application/octet-stream",
      "X-Attachment-Name": encodeURIComponent(filename),
    },
    body: file,
  });
  return parseResponse<ZeusAttachmentUploadResponse>(res, tr("上传图片失败"));
}

export async function sendZeusMessage(
  threadId: string,
  body: Partial<SendZeusMessageRequest>,
): Promise<ZeusTurnAcceptedResponse> {
  const res = await fetch(
    `/api/zeus/threads/${encodeURIComponent(threadId)}/messages`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        message: "",
        record_only: false,
        locale: activeLocale(),
        ...body,
      }),
    },
  );
  return parseResponse<ZeusTurnAcceptedResponse>(res, tr("发送消息给 Zeus 失败"));
}

export async function getZeusTurn(turnId: string): Promise<ZeusTurnStatusResponse> {
  const res = await fetch(`/api/zeus/turns/${encodeURIComponent(turnId)}`, {
    cache: "no-store",
  });
  return parseResponse<ZeusTurnStatusResponse>(res, tr("读取 Zeus 回合状态失败"));
}

export async function steerZeusThread(
  threadId: string,
  body: Partial<SteerZeusThreadRequest>,
): Promise<ZeusSteerResponse> {
  const res = await fetch(
    `/api/zeus/threads/${encodeURIComponent(threadId)}/steer`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        message: "",
        record_only: false,
        locale: activeLocale(),
        ...body,
      }),
    },
  );
  return parseResponse<ZeusSteerResponse>(res, tr("中途插话或排队失败"));
}

export async function cancelZeusTurn(
  turnId: string,
  body?: Partial<CancelZeusTurnRequest>,
): Promise<ZeusTurnStatusResponse> {
  const res = await fetch(
    `/api/zeus/turns/${encodeURIComponent(turnId)}/cancel`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body ?? {}),
    },
  );
  return parseResponse<ZeusTurnStatusResponse>(res, tr("中断 Zeus 回合失败"));
}

// ── Projects & Engine ───────────────────────────────────────────────────

export async function listZeusProjects(options?: {
  includeArchived?: boolean;
}): Promise<ZeusProjectListResponse> {
  const url =
    options?.includeArchived === false
      ? "/api/zeus/projects?include_archived=false"
      : "/api/zeus/projects";
  const res = await fetch(url, { cache: "no-store" });
  return parseResponse<ZeusProjectListResponse>(res, tr("加载项目列表失败"));
}

export async function getZeusEngineStatus(refresh = false): Promise<ZeusEngineStatusResponse> {
  const url = refresh ? "/api/zeus/engine?refresh=1" : "/api/zeus/engine";
  const res = await fetch(url, { cache: "no-store" });
  return parseResponse<ZeusEngineStatusResponse>(res, tr("加载引擎状态失败"));
}

// ── Escalations ─────────────────────────────────────────────────────────

export interface ListEscalationsParams {
  scope?: EscalationView["scope"];
  status?: EscalationView["status"];
  projectId?: string;
  threadId?: string;
}

export async function listEscalations(
  params: ListEscalationsParams = {},
): Promise<EscalationListResponse> {
  const query = new URLSearchParams();
  if (params.scope) query.set("scope", params.scope);
  if (params.status) query.set("status", params.status);
  if (params.projectId) query.set("project_id", params.projectId);
  if (params.threadId) query.set("thread_id", params.threadId);
  const qs = query.toString();
  const res = await fetch(qs ? `/api/escalations?${qs}` : "/api/escalations", {
    cache: "no-store",
  });
  return parseResponse<EscalationListResponse>(res, tr("加载裁决列表失败"));
}

export async function ackEscalation(escalationId: string): Promise<EscalationResponse> {
  const res = await fetch(
    `/api/escalations/${encodeURIComponent(escalationId)}/ack`,
    { method: "POST" },
  );
  return parseResponse<EscalationResponse>(res, tr("确认裁决状态失败"));
}

export async function resolveEscalation(
  escalationId: string,
  body: ResolveEscalationRequest,
): Promise<EscalationResolveResponse> {
  const res = await fetch(
    `/api/escalations/${encodeURIComponent(escalationId)}/resolve`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ locale: activeLocale(), ...body }),
    },
  );
  return parseResponse<EscalationResolveResponse>(res, tr("提交裁决失败"));
}

export async function overrideEscalation(
  escalationId: string,
  body: OverrideEscalationRequest,
): Promise<EscalationOverrideResponse> {
  const res = await fetch(
    `/api/escalations/${encodeURIComponent(escalationId)}/override`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    },
  );
  return parseResponse<EscalationOverrideResponse>(res, tr("覆盖裁决失败"));
}

// ── Nyx Context Vault ───────────────────────────────────────────────────

export async function getNyxStatus(): Promise<NyxContextStatusResponse> {
  const res = await fetch("/api/context/status", { cache: "no-store" });
  return parseResponse<NyxContextStatusResponse>(res, tr("加载 Nyx 上下文状态失败"));
}

export async function listNyxDocs(): Promise<NyxDocListResponse> {
  const res = await fetch("/api/context/docs", { cache: "no-store" });
  return parseResponse<NyxDocListResponse>(res, tr("加载 Nyx 文档列表失败"));
}

export async function getNyxDoc(
  kind: NyxDocSummary["kind"],
  slug?: string,
): Promise<NyxDocResponse> {
  const path =
    kind === "profile" || kind === "handoff"
      ? `/api/context/docs/${encodeURIComponent(kind)}`
      : `/api/context/docs/${encodeURIComponent(kind)}/${encodeURIComponent(slug ?? "")}`;
  const res = await fetch(path, { cache: "no-store" });
  return parseResponse<NyxDocResponse>(res, tr("读取 Nyx 文档失败"));
}

export async function updateNyxProfile(
  content: string,
  mode: UpdateProfileRequest["mode"] = "replace",
): Promise<NyxDocResponse> {
  const res = await fetch("/api/context/docs/profile", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ content, mode } satisfies UpdateProfileRequest),
  });
  return parseResponse<NyxDocResponse>(res, tr("保存 profile.md 失败"));
}

export async function updateNyxProject(
  slug: string,
  content: string,
  mode: UpdateNyxProjectRequest["mode"] = "replace",
): Promise<NyxDocResponse> {
  const res = await fetch(`/api/context/docs/project/${encodeURIComponent(slug)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ content, mode } satisfies UpdateNyxProjectRequest),
  });
  return parseResponse<NyxDocResponse>(res, tr("保存项目记忆失败"));
}

export async function upsertNyxLesson(
  body: Pick<UpsertNyxLessonRequest, "title"> & Partial<Omit<UpsertNyxLessonRequest, "title">>,
): Promise<NyxDocResponse> {
  const payload: UpsertNyxLessonRequest = {
    lesson_id: body.lesson_id ?? null,
    title: body.title,
    trigger: body.trigger ?? "",
    rule: body.rule ?? "",
    body: body.body ?? "",
    project_slug: body.project_slug ?? null,
    tags: body.tags ?? [],
    grounding_refs: body.grounding_refs ?? [],
  };
  const res = await fetch("/api/context/docs/lessons", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return parseResponse<NyxDocResponse>(res, tr("保存记忆便签失败"));
}

export async function searchNyxContext(
  body: Pick<NyxSearchRequest, "query"> & Partial<Omit<NyxSearchRequest, "query">>,
): Promise<NyxSearchResponse> {
  const payload: NyxSearchRequest = {
    query: body.query,
    include_retired: body.include_retired ?? false,
    limit: body.limit ?? 12,
    sources: body.sources ?? ["memory", "transcripts"],
    modes: body.modes,
    project_slug: body.project_slug ?? null,
  };
  const res = await fetch("/api/context/search", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return parseResponse<NyxSearchResponse>(res, tr("检索 Nyx 上下文失败"));
}

export async function listNyxOverrides(): Promise<NyxOverridesResponse> {
  const res = await fetch("/api/context/overrides", { cache: "no-store" });
  return parseResponse<NyxOverridesResponse>(res, tr("加载裁决覆盖历史失败"));
}

// ── Verification Receipts & Artifacts (Trust-1 Read-Only API) ───────────

export async function listProjectVerificationReceipts(
  projectSlug: string,
  options?: { runId?: string | null; limit?: number; deduplicate?: boolean },
): Promise<VerificationReceiptsResponse> {
  const params = new URLSearchParams();
  if (options?.limit != null) params.set("limit", String(options.limit));
  if (options?.runId && options.runId.trim()) params.set("run_id", options.runId.trim());
  if (options?.deduplicate) params.set("deduplicate", "true");
  const qs = params.toString();
  const base = `/api/projects/${encodeURIComponent(projectSlug)}/verification-receipts`;
  const res = await fetch(qs ? `${base}?${qs}` : base, { cache: "no-store" });
  return parseResponse<VerificationReceiptsResponse>(res, tr("加载验货证据包失败"));
}

export async function fetchVerificationArtifactText(artifactUrl: string): Promise<string> {
  if (!artifactUrl.startsWith("/api/projects/")) {
    throw new ApiError(tr("非法的验货产物地址"), 400);
  }
  const res = await fetch(artifactUrl, { cache: "no-store" });
  if (!res.ok) {
    let message = tr("读取验货日志产物失败");
    try {
      const body: unknown = await res.json();
      if (
        body &&
        typeof body === "object" &&
        "error" in body &&
        typeof (body as { error?: unknown }).error === "string"
      ) {
        message = (body as { error: string }).error;
      }
    } catch {
      // keep fallback
    }
    throw new ApiError(message, res.status);
  }
  return res.text();
}

// ── Zeus Ephemeral Side Chat & Project Git Diff ─────────────────────────

export async function runZeusSideChat(
  body: ZeusSideChatRequest,
  signal?: AbortSignal,
): Promise<ZeusSideChatResponse> {
  const res = await fetch("/api/zeus/side-chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      ...body,
      locale: body.locale ?? activeLocale(),
    }),
    signal,
  });
  return parseResponse<ZeusSideChatResponse>(res, tr("Side Chat 追问失败"));
}

export async function getProjectGitDiff(
  slug: string,
  signal?: AbortSignal,
): Promise<ProjectGitDiffResponse> {
  const res = await fetch(`/api/projects/${encodeURIComponent(slug)}/git/diff`, {
    cache: "no-store",
    signal,
  });
  return parseResponse<ProjectGitDiffResponse>(res, tr("加载项目 Git 变更失败"));
}

import { ApiError } from "./client";
import type { components } from "./schema";

type Schemas = components["schemas"];

export type GitHubRepoInfo = Schemas["GitHubRepoInfo"];
export type PullRequestChecksSummary = Schemas["PullRequestChecksSummary"];
export type PullRequestSummary = Schemas["PullRequestSummary"];
export type ProjectGitHubStatus = Schemas["ProjectGitHubStatus"];
export type PullRequestCheckItem = Schemas["PullRequestCheckItem"];
export type PullRequestChecksResponse = Schemas["PullRequestChecksResponse"];
export type GitHubActionRequest = Schemas["GitHubActionRequest"];
export type GitHubActionPayload = {
  action: GitHubActionRequest["action"];
  commit_message?: string | null;
  pr_title?: string | null;
  pr_body?: string | null;
  pr_base?: string | null;
  draft?: boolean;
  pr_number?: number | null;
  merge_method?: MergeMethod;
  confirm_default_branch?: boolean;
  confirm_merge_override?: boolean;
};
export type GitHubActionResponse = Schemas["GitHubActionResponse"];
export type GitHubActionKind = GitHubActionRequest["action"];
export type MergeMethod = NonNullable<GitHubActionRequest["merge_method"]>;

export class GitHubApiError extends ApiError {
  readonly errorCode: string | null;

  constructor(status: number, message: string, errorCode: string | null = null) {
    super(message, status);
    this.name = "GitHubApiError";
    this.errorCode = errorCode;
  }
}

async function parseGitHubResponse<T>(response: Response, fallback: string): Promise<T> {
  const text = await response.text();
  let parsed: unknown = null;
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = null;
    }
  }
  if (!response.ok) {
    const record = parsed && typeof parsed === "object" ? (parsed as Record<string, unknown>) : null;
    const message =
      (typeof record?.error === "string" && record.error) ||
      (typeof record?.detail === "string" && record.detail) ||
      fallback;
    const errorCode = typeof record?.error_code === "string" ? record.error_code : null;
    throw new GitHubApiError(response.status, message, errorCode);
  }
  return parsed as T;
}

export async function getProjectGitHubStatus(
  slug: string,
  options?: { refresh?: boolean; signal?: AbortSignal },
): Promise<ProjectGitHubStatus> {
  const params = new URLSearchParams();
  if (options?.refresh) {
    params.set("refresh", "true");
  }
  const qs = params.toString();
  const url = `/api/projects/${encodeURIComponent(slug)}/github/status${qs ? `?${qs}` : ""}`;
  const response = await fetch(url, {
    method: "GET",
    headers: { Accept: "application/json" },
    signal: options?.signal,
  });
  return parseGitHubResponse<ProjectGitHubStatus>(response, "获取 Git / GitHub 状态失败");
}

export async function getProjectPullRequestChecks(
  slug: string,
  prNumber: number,
  options?: { refresh?: boolean; signal?: AbortSignal },
): Promise<PullRequestChecksResponse> {
  const params = new URLSearchParams();
  if (options?.refresh) {
    params.set("refresh", "true");
  }
  const qs = params.toString();
  const url = `/api/projects/${encodeURIComponent(slug)}/github/pulls/${encodeURIComponent(String(prNumber))}/checks${qs ? `?${qs}` : ""}`;
  const response = await fetch(url, {
    method: "GET",
    headers: { Accept: "application/json" },
    signal: options?.signal,
  });
  return parseGitHubResponse<PullRequestChecksResponse>(response, "加载 PR Checks 明细失败");
}

export async function runProjectGitHubAction(
  slug: string,
  payload: GitHubActionPayload,
): Promise<GitHubActionResponse> {
  const url = `/api/projects/${encodeURIComponent(slug)}/github/actions`;
  const response = await fetch(url, {
    method: "POST",
    headers: {
      Accept: "application/json",
      "Content-Type": "application/json",
    },
    body: JSON.stringify(payload),
  });
  return parseGitHubResponse<GitHubActionResponse>(response, "执行 Git / PR 动作失败");
}

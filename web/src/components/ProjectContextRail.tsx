/*
 * Right-side Project Q&A Context Rail
 * Automatically pulls up chronological Q&A history for a project when a new turn
 * references a project whose earlier conversation was buried by other projects.
 */
import {
  ArrowUpRight,
  Check,
  FolderGit2,
  History,
  MessageSquare,
  Sparkles,
  Tag,
  X,
} from "lucide-react";
import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  getZeusProjectMessages,
  updateZeusProjectAliases,
  type ZeusMessageView,
  type ZeusProjectMessagesResponse,
} from "../api/zeusClient";
import { useI18n } from "../i18n";
import { cn } from "../lib/cn";
import { tokenizeInlineCode, tokenizeInlineMarkdown } from "../lib/inlineCode";
import { UiBadge } from "./ui/badge";
import { Button } from "./ui/button";
import { Separator } from "./ui/separator";

interface QAPair {
  key: string;
  user: ZeusMessageView | null;
  assistant: ZeusMessageView | null;
  createdAt: string;
  generation: number;
  anchorMessageId: string;
  threadId: string;
}

function groupMessagesIntoQA(messages: ZeusMessageView[]): QAPair[] {
  const pairs: QAPair[] = [];
  let idx = 0;
  while (idx < messages.length) {
    const cur = messages[idx];
    if (cur.role === "user" && idx + 1 < messages.length && messages[idx + 1].role === "assistant") {
      const next = messages[idx + 1];
      pairs.push({
        key: `${cur.message_id}-${next.message_id}`,
        user: cur,
        assistant: next,
        createdAt: cur.created_at,
        generation: cur.generation ?? 0,
        anchorMessageId: cur.message_id,
        threadId: cur.thread_id,
      });
      idx += 2;
      continue;
    }
    pairs.push({
      key: cur.message_id,
      user: cur.role === "user" ? cur : null,
      assistant: cur.role === "assistant" ? cur : null,
      createdAt: cur.created_at,
      generation: cur.generation ?? 0,
      anchorMessageId: cur.message_id,
      threadId: cur.thread_id,
    });
    idx += 1;
  }
  return pairs;
}

function formatShortTime(iso: string): string {
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return "";
  const mo = String(dt.getMonth() + 1).padStart(2, "0");
  const da = String(dt.getDate()).padStart(2, "0");
  const hh = String(dt.getHours()).padStart(2, "0");
  const mm = String(dt.getMinutes()).padStart(2, "0");
  return `${mo}-${da} ${hh}:${mm}`;
}

export interface ProjectContextRailProps {
  projectSlug: string;
  routingSource?: string | null;
  routingReason?: string | null;
  autoPulled?: boolean;
  refreshKey?: number;
  onClose: () => void;
  onFocusMessage: (messageId: string, threadId?: string) => void;
  onOpenRuns: (projectSlug: string) => void;
  onContinueProject: (projectSlug: string) => void;
  onAliasesUpdated?: () => void;
}

function renderInlineCodeNodes(text: string, keyPrefix: string) {
  return tokenizeInlineCode(text).map((tok, idx) =>
    tok.kind === "code" ? (
      <code
        key={`${keyPrefix}-c-${idx}`}
        className="mx-0.5 inline rounded border border-border/65 bg-secondary/75 px-1 py-0.5 font-mono text-[0.9em] font-medium text-foreground [box-decoration-break:clone]"
      >
        {tok.value}
      </code>
    ) : (
      <Fragment key={`${keyPrefix}-t-${idx}`}>{tok.value}</Fragment>
    ),
  );
}

function InlinePreviewMarkdown({ text }: { text: string }) {
  const tokens = tokenizeInlineMarkdown(text);
  if (tokens.length === 0) return null;
  return (
    <>
      {tokens.map((tok, idx) => {
        if (tok.kind === "code") {
          return (
            <code
              key={idx}
              className="mx-0.5 inline rounded border border-border/65 bg-secondary/75 px-1 py-0.5 font-mono text-[0.9em] font-medium text-foreground [box-decoration-break:clone]"
            >
              {tok.value}
            </code>
          );
        }
        if (tok.kind === "strong") {
          return (
            <strong key={idx} className="font-semibold text-foreground">
              {renderInlineCodeNodes(tok.value, `s-${idx}`)}
            </strong>
          );
        }
        return <Fragment key={idx}>{tok.value}</Fragment>;
      })}
    </>
  );
}

export function ProjectContextRail({
  projectSlug,
  routingSource,
  routingReason,
  autoPulled,
  refreshKey = 0,
  onClose,
  onFocusMessage,
  onOpenRuns,
  onContinueProject,
  onAliasesUpdated,
}: ProjectContextRailProps) {
  const { t } = useI18n();
  const [data, setData] = useState<ZeusProjectMessagesResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [editingAliases, setEditingAliases] = useState(false);
  const [aliasDraft, setAliasDraft] = useState("");
  const [savingAliases, setSavingAliases] = useState(false);
  const [savedNotice, setSavedNotice] = useState(false);
  const editingAliasesRef = useRef(false);
  const reqSeqRef = useRef(0);

  useEffect(() => {
    editingAliasesRef.current = editingAliases;
  }, [editingAliases]);

  useEffect(() => {
    setEditingAliases(false);
    setData(null);
  }, [projectSlug]);

  const loadData = useCallback(async () => {
    const reqSeq = ++reqSeqRef.current;
    setLoading(true);
    setError(null);
    try {
      const res = await getZeusProjectMessages(projectSlug, 50);
      if (reqSeq !== reqSeqRef.current) return;
      setData(res);
      if (!editingAliasesRef.current) {
        setAliasDraft((res.project.aliases ?? []).join(", "));
      }
    } catch (err) {
      if (reqSeq !== reqSeqRef.current) return;
      setError(err instanceof Error ? err.message : t("加载同项目历史问答失败"));
    } finally {
      if (reqSeq === reqSeqRef.current) {
        setLoading(false);
      }
    }
  }, [projectSlug, t]);

  useEffect(() => {
    void loadData();
  }, [loadData, refreshKey]);

  const pairs = useMemo(() => groupMessagesIntoQA(data?.messages ?? []), [data?.messages]);

  async function handleSaveAliases() {
    setSavingAliases(true);
    try {
      const parsed = aliasDraft
        .split(/[,，\n]/)
        .map((s) => s.trim())
        .filter(Boolean);
      const updated = await updateZeusProjectAliases(projectSlug, parsed);
      setData((prev) => (prev ? { ...prev, project: updated.project } : prev));
      setEditingAliases(false);
      setSavedNotice(true);
      onAliasesUpdated?.();
      window.setTimeout(() => setSavedNotice(false), 1800);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("更新项目口语别名失败"));
    } finally {
      setSavingAliases(false);
    }
  }

  return (
    <aside
      id="zeus-project-context-rail"
      data-project-slug={projectSlug}
      aria-label={t("同项目历史问答")}
      className={cn(
        "fixed inset-y-0 right-0 z-30 flex w-full max-w-[380px] flex-col border-l border-border bg-card shadow-popover",
        "lg:static lg:z-auto lg:w-[368px] lg:shrink-0 lg:shadow-none",
      )}
    >
      {/* Header */}
      <div className="flex items-start justify-between gap-2 border-b border-border px-4 py-3">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <FolderGit2 className="size-4 shrink-0 text-primary" />
            <h2 className="truncate text-sm font-semibold text-foreground">
              {data?.project.name ?? projectSlug}
            </h2>
            <UiBadge size="sm" variant="outline" className="shrink-0 font-mono text-3xs">
              #{projectSlug}
            </UiBadge>
          </div>
          <div className="mt-1 flex flex-wrap items-center gap-1.5 text-2xs text-muted-foreground">
            <span className="inline-flex items-center gap-1">
              <History className="size-3 text-primary/80" />
              {t("同项目问答")} · {pairs.length} {t("轮")}
            </span>
            {autoPulled && (
              <UiBadge size="sm" variant="default" className="text-3xs">
                <Sparkles className="size-2.5" />
                <span>{t("自动拉回")}</span>
              </UiBadge>
            )}
          </div>
          {routingReason && (
            <p
              className="mt-1 truncate text-3xs text-muted-foreground"
              title={`${routingSource ?? "router"}: ${routingReason}`}
            >
              {routingReason}
            </p>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-0.5">
          <Button
            type="button"
            id="zeus-project-rail-aliases-btn"
            variant="ghost"
            size="icon-xs"
            title={t("配置语音口语别名")}
            aria-label={t("配置语音口语别名")}
            onClick={() => setEditingAliases((v) => !v)}
          >
            <Tag className="size-3.5 text-primary/85" />
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="icon-xs"
            title={t("查看项目运行")}
            aria-label={t("查看项目运行")}
            onClick={() => onOpenRuns(projectSlug)}
          >
            <ArrowUpRight className="size-3.5 text-primary/85" />
          </Button>
          <Button
            type="button"
            id="zeus-project-rail-close"
            variant="ghost"
            size="icon-xs"
            title={t("收起右侧上下文")}
            aria-label={t("收起右侧上下文")}
            onClick={onClose}
          >
            <X className="size-3.5" />
          </Button>
        </div>
      </div>

      {/* Optional spoken/voice aliases editor */}
      {editingAliases && (
        <div className="border-b border-border bg-secondary/50 px-4 py-2.5">
          <label
            htmlFor="zeus-project-aliases-input"
            className="block text-2xs font-medium text-foreground"
          >
            {t("语音口语别名（逗号分隔，用于免 @ 自动识别）")}
          </label>
          <div className="mt-1.5 flex items-center gap-1.5">
            <input
              id="zeus-project-aliases-input"
              type="text"
              className="h-8 flex-1 rounded-md border border-border bg-background px-2.5 text-xs text-foreground outline-none focus:border-ring focus:ring-2 focus:ring-ring/20"
              placeholder={t("例如：船只识别, 重识别, 船舶实验")}
              value={aliasDraft}
              onChange={(e) => setAliasDraft(e.currentTarget.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") void handleSaveAliases();
              }}
            />
            <Button
              type="button"
              id="zeus-project-aliases-save"
              variant="default"
              size="xs"
              disabled={savingAliases}
              onClick={() => void handleSaveAliases()}
            >
              {t("保存")}
            </Button>
          </div>
        </div>
      )}

      {savedNotice && (
        <div className="flex items-center gap-1.5 border-b border-border bg-primary/[0.06] px-4 py-1.5 text-2xs text-primary">
          <Check className="size-3" />
          <span>{t("已保存项目语音别名")}</span>
        </div>
      )}

      {/* Compact project summary + alias chips */}
      {data && (data.summary_excerpt || (data.project.aliases && data.project.aliases.length > 0)) && (
        <div className="border-b border-border/80 bg-background/60 px-4 py-2.5 text-2xs text-muted-foreground">
          {data.summary_excerpt && (
            <p className="m-0 line-clamp-2 leading-relaxed">{data.summary_excerpt}</p>
          )}
          {data.project.aliases && data.project.aliases.length > 0 && (
            <div className="mt-1.5 flex flex-wrap items-center gap-1">
              <span className="text-3xs text-muted-foreground">{t("别名")}:</span>
              {data.project.aliases.map((alias) => (
                <UiBadge key={alias} size="sm" variant="muted" className="text-3xs">
                  {alias}
                </UiBadge>
              ))}
            </div>
          )}
        </div>
      )}

      {/* Chronological Q&A Stream */}
      <div className="flex-1 overflow-y-auto px-3.5 py-3">
        {loading && !data ? (
          <div className="py-8 text-center text-xs text-muted-foreground">
            {t("正在拉取同项目历史问答…")}
          </div>
        ) : error ? (
          <div className="rounded-lg border border-error/30 bg-error-surface p-3 text-xs text-error-foreground">
            {error}
          </div>
        ) : pairs.length === 0 ? (
          <div className="flex flex-col items-center gap-2 py-10 text-center text-xs text-muted-foreground">
            <MessageSquare className="size-5 text-primary/60" />
            <p className="m-0 max-w-[260px] leading-relaxed">
              {t("该项目尚无历史问答记录。后续对话提及项目名称或口语别名时，问答将自动归集到此处。")}
            </p>
          </div>
        ) : (
          <div className="flex flex-col gap-2.5">
            {pairs.map((pair, idx) => {
              const isLatest = idx === pairs.length - 1;
              return (
                <button
                  key={pair.key}
                  type="button"
                  data-rail-qa-anchor={pair.anchorMessageId}
                  onClick={() => onFocusMessage(pair.anchorMessageId, pair.threadId)}
                  className={cn(
                    "group flex w-full cursor-pointer flex-col gap-1.5 rounded-xl border p-3 text-left transition-colors",
                    isLatest
                      ? "border-primary/40 bg-primary/[0.05] hover:border-primary/60"
                      : "border-border/80 bg-background hover:border-border hover:bg-secondary/40",
                  )}
                >
                  <div className="flex items-center justify-between gap-2 font-mono text-3xs text-muted-foreground">
                    <span>
                      #{idx + 1} · {formatShortTime(pair.createdAt)}
                    </span>
                    <span className={cn(isLatest && "font-semibold text-primary")}>
                      {isLatest ? t("最新轮次") : `gen#${pair.generation}`}
                    </span>
                  </div>

                  {pair.user && (
                    <div className="text-xs font-medium leading-snug text-foreground">
                      <span className="mr-1 text-primary">{t("问")}：</span>
                      <span className="line-clamp-3 whitespace-pre-wrap break-words">
                        <InlinePreviewMarkdown text={pair.user.content} />
                      </span>
                    </div>
                  )}

                  {pair.assistant && (
                    <>
                      <Separator className="my-0.5 opacity-60" />
                      <div className="text-2xs leading-relaxed text-muted-foreground">
                        <span className="mr-1 font-medium text-foreground/80">{t("答")}：</span>
                        <span className="line-clamp-4 whitespace-pre-wrap break-words">
                          <InlinePreviewMarkdown text={pair.assistant.content} />
                        </span>
                      </div>
                    </>
                  )}
                </button>
              );
            })}
          </div>
        )}
      </div>

      {/* Footer */}
      <div className="border-t border-border px-3.5 py-2.5">
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="w-full justify-center"
          onClick={() => onContinueProject(projectSlug)}
        >
          <MessageSquare className="size-3.5 text-primary" />
          <span>{t("锚定 @{slug} 继续提问", { slug: projectSlug })}</span>
        </Button>
      </div>
    </aside>
  );
}

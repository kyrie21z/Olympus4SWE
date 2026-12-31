/*
 * Unified Right Multi-Tab Drawer (Side Chat + Diff File Tree + Project Q&A)
 * Preserves collapsed floating recall capsule for auto-pulled buried project context,
 * and mounts `#zeus-project-context-rail` strictly when open.
 */
import {
  ArrowUpRight,
  Check,
  ChevronDown,
  FileDiff,
  History,
  Maximize2,
  MessageSquare,
  MessageSquareText,
  Minimize2,
  Tag,
  X,
} from "lucide-react";
import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  getZeusProjectMessages,
  updateZeusProjectAliases,
  type ZeusMessageView,
  type ZeusProjectMessagesResponse,
  type ZeusProjectView,
} from "../api/zeusClient";
import { useI18n } from "../i18n";
import { cn } from "../lib/cn";
import { tokenizeInlineCode, tokenizeInlineMarkdown } from "../lib/inlineCode";
import type { RightPanelTab } from "../lib/rightPanelState";
import { DiffPanel } from "./diffs/DiffPanel";
import { Button } from "./ui/button";
import { SideThreadPane } from "./zeus/SideThreadPane";
import type { UseSideChatResult } from "./zeus/useSideChat";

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
  projectSlug: string | null;
  projects: readonly ZeusProjectView[];
  activeTab: RightPanelTab;
  onTabChange: (tab: RightPanelTab) => void;
  expanded: boolean;
  expandedWidth: boolean;
  onToggleExpanded: () => void;
  onToggleExpandedWidth: () => void;
  activeRunId?: string | null;
  sideChat: UseSideChatResult;
  onPromoteSideChat: (text: string) => void;
  routingSource?: string | null;
  routingReason?: string | null;
  autoPulled?: boolean;
  refreshKey?: number;
  onCollapse?: () => void;
  onClose: () => void;
  onFocusMessage: (messageId: string, threadId?: string) => void;
  onOpenRuns: (projectSlug: string) => void;
  onContinueProject: (projectSlug: string) => void;
  onAliasesUpdated?: () => void;
}

function isTechnicalMetadataExcerpt(excerpt: string | null | undefined): boolean {
  if (!excerpt) return true;
  const trimmed = excerpt.trim();
  if (!trimmed) return true;
  return /\bSlug:\s*`?[^`\n]+`?\s*[-—·]\s*Root:/i.test(trimmed);
}

function renderInlineCodeNodes(text: string, keyPrefix: string) {
  return tokenizeInlineCode(text).map((tok, idx) =>
    tok.kind === "code" ? (
      <code
        key={`${keyPrefix}-c-${idx}`}
        className="mx-0.5 inline rounded bg-muted/70 px-1 py-0.5 font-mono text-[0.9em] font-medium text-foreground [box-decoration-break:clone]"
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
              className="mx-0.5 inline rounded bg-muted/70 px-1 py-0.5 font-mono text-[0.9em] font-medium text-foreground [box-decoration-break:clone]"
            >
              {tok.value}
            </code>
          );
        }
        if (tok.kind === "strong") {
          return (
            <strong key={idx} className="font-medium text-foreground">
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
  projects,
  activeTab,
  onTabChange,
  expanded,
  expandedWidth,
  onToggleExpanded,
  onToggleExpandedWidth,
  sideChat,
  onPromoteSideChat,
  routingSource,
  routingReason,
  autoPulled,
  refreshKey = 0,
  onCollapse,
  onClose,
  onFocusMessage,
  onOpenRuns,
  onContinueProject,
  onAliasesUpdated,
}: ProjectContextRailProps) {
  const { t } = useI18n();
  const [data, setData] = useState<ZeusProjectMessagesResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [editingAliases, setEditingAliases] = useState(false);
  const [aliasDraft, setAliasDraft] = useState("");
  const [savingAliases, setSavingAliases] = useState(false);
  const [savedNotice, setSavedNotice] = useState(false);
  const editingAliasesRef = useRef(false);
  const reqSeqRef = useRef(0);
  const closeDrawerRef = useRef(onCollapse ?? onToggleExpanded);
  closeDrawerRef.current = onCollapse ?? onToggleExpanded;

  const qaProjectSlug = useMemo(() => {
    if (projectSlug) return projectSlug;
    const activeProj = projects.find((p) => !p.is_archived);
    return activeProj?.slug ?? projects[0]?.slug ?? null;
  }, [projectSlug, projects]);

  const activeProjectName = useMemo(() => {
    const slug = projectSlug ?? qaProjectSlug;
    if (!slug) return null;
    return projects.find((p) => p.slug === slug)?.name ?? slug;
  }, [projectSlug, projects, qaProjectSlug]);

  useEffect(() => {
    editingAliasesRef.current = editingAliases;
  }, [editingAliases]);

  useEffect(() => {
    if (!expanded) {
      setEditingAliases(false);
    }
  }, [expanded]);

  // Close right drawer on Escape without interfering with open modal dialogs.
  useEffect(() => {
    if (!expanded) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      if (document.querySelector('dialog[open], [role="dialog"]')) return;
      if (editingAliasesRef.current) {
        setEditingAliases(false);
        return;
      }
      closeDrawerRef.current();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [expanded]);

  useEffect(() => {
    setEditingAliases(false);
    setData(null);
  }, [qaProjectSlug]);

  const loadData = useCallback(async () => {
    if (!qaProjectSlug) {
      setData(null);
      setLoading(false);
      setError(null);
      return;
    }
    const reqSeq = ++reqSeqRef.current;
    setLoading(true);
    setError(null);
    try {
      const res = await getZeusProjectMessages(qaProjectSlug, 50);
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
  }, [qaProjectSlug, t]);

  useEffect(() => {
    if (!qaProjectSlug) return;
    if (!expanded && !projectSlug) return;
    void loadData();
  }, [expanded, loadData, projectSlug, qaProjectSlug, refreshKey]);

  const pairs = useMemo(() => groupMessagesIntoQA(data?.messages ?? []), [data?.messages]);

  async function handleSaveAliases() {
    if (!qaProjectSlug) return;
    setSavingAliases(true);
    try {
      const parsed = aliasDraft
        .split(/[,，\n]/)
        .map((s) => s.trim())
        .filter(Boolean);
      const updated = await updateZeusProjectAliases(qaProjectSlug, parsed);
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

  const displayTitle = data?.project.name ?? activeProjectName ?? qaProjectSlug ?? "";
  const visibleSummaryExcerpt =
    data?.summary_excerpt && !isTechnicalMetadataExcerpt(data.summary_excerpt)
      ? data.summary_excerpt
      : null;
  const hasVisibleAliases = Boolean(data?.project.aliases && data.project.aliases.length > 0);

  // Collapsed state: never mount `#zeus-project-context-rail`; only show recall capsule if a project is bound.
  if (!expanded) {
    if (!projectSlug) {
      return null;
    }
    return (
      <div
        className="zeus-project-rail-floating-host"
        data-testid="zeus-project-rail-floating-host"
        data-expanded="false"
        data-project-slug={projectSlug}
      >
        <div
          className="zeus-project-rail-capsule shadow-edge"
          data-testid="project-rail-floating-capsule"
          data-expanded="false"
          data-auto-pulled={autoPulled ? "true" : "false"}
          data-project-slug={projectSlug}
        >
          <button
            type="button"
            id="zeus-project-rail-trigger"
            data-testid="project-rail-floating-trigger"
            aria-expanded={false}
            className="zeus-live-stage-capsule-main"
            onClick={onToggleExpanded}
            title={t("展开会话召回")}
          >
            <History
              className={cn(
                "size-3.5 shrink-0",
                autoPulled ? "text-primary" : "text-muted-foreground",
              )}
              aria-hidden="true"
            />
            <span className="zeus-live-stage-capsule-label">
              <span className="zeus-live-stage-capsule-secondary">{t("会话召回")}</span>
              <span className="zeus-live-stage-capsule-sep" aria-hidden="true">
                ·
              </span>
              <span className="zeus-live-stage-capsule-primary max-w-[120px] truncate">
                {displayTitle}
              </span>
              {pairs.length > 0 && (
                <>
                  <span className="zeus-live-stage-capsule-sep" aria-hidden="true">
                    ·
                  </span>
                  <span className="zeus-live-stage-capsule-secondary tabular-nums">
                    {pairs.length} {t("轮")}
                  </span>
                </>
              )}
            </span>
            <ChevronDown
              className="zeus-live-stage-capsule-chevron size-3.5 shrink-0"
              data-rotated="false"
              aria-hidden="true"
            />
          </button>

          <span className="zeus-live-stage-capsule-divider" aria-hidden="true" />
          <button
            type="button"
            data-testid="project-rail-capsule-dismiss"
            className="zeus-live-stage-capsule-detail"
            onClick={onClose}
            aria-label={t("关闭会话召回")}
            title={t("关闭会话召回")}
          >
            <X className="size-3" aria-hidden="true" />
          </button>
        </div>
      </div>
    );
  }

  const tabs: Array<{
    id: RightPanelTab;
    testId: string;
    label: string;
    icon: typeof MessageSquareText;
  }> = [
    {
      id: "side_chat",
      testId: "right-panel-tab-side-chat",
      label: "Side Chat",
      icon: MessageSquareText,
    },
    {
      id: "diff",
      testId: "right-panel-tab-diff",
      label: t("变更 Diff"),
      icon: FileDiff,
    },
    {
      id: "project_qa",
      testId: "right-panel-tab-project-qa",
      label: t("项目问答"),
      icon: History,
    },
  ];

  return (
    <aside
      id="zeus-project-context-rail"
      data-testid="zeus-project-context-rail"
      data-active-tab={activeTab}
      data-panel-width={expandedWidth ? "expanded" : "narrow"}
      data-project-slug={projectSlug ?? qaProjectSlug ?? undefined}
      aria-label={t("右侧工作区抽屉")}
      className={cn(
        "flex h-full min-w-0 shrink-0 flex-col overflow-hidden border-l border-border bg-card",
        expandedWidth
          ? "w-[min(760px,calc(100vw-80px))]"
          : "w-[min(380px,100vw)]",
      )}
    >
      {/* Flat 3-Tab Strip (Level 1 outer border + 1px hairline divider, zero pills) */}
      <div className="flex shrink-0 items-center justify-between gap-1 border-b border-border/70 px-2.5">
        <div
          role="tablist"
          data-testid="right-panel-tabs"
          aria-label={t("右侧抽屉标签页")}
          className="flex min-w-0 flex-1 items-center gap-0.5"
        >
          {tabs.map((tab) => {
            const Icon = tab.icon;
            const active = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={active}
                data-testid={tab.testId}
                onClick={() => onTabChange(tab.id)}
                className={cn(
                  "inline-flex min-w-0 cursor-pointer items-center gap-1.5 border-b-2 px-2 py-2.5 text-xs whitespace-nowrap transition-colors",
                  active
                    ? "border-b-primary font-medium text-foreground"
                    : "border-b-transparent font-normal text-muted-foreground hover:text-foreground",
                )}
              >
                <Icon className="size-3.5 shrink-0" aria-hidden="true" />
                <span className="truncate">{tab.label}</span>
              </button>
            );
          })}
        </div>

        <div className="flex shrink-0 items-center gap-0.5">
          <Button
            type="button"
            variant="ghost"
            size="icon-xs"
            data-testid="right-panel-width-toggle"
            aria-pressed={expandedWidth}
            title={expandedWidth ? t("恢复窄抽屉宽度") : t("展开宽视图")}
            aria-label={expandedWidth ? t("恢复窄抽屉宽度") : t("展开宽视图")}
            onClick={onToggleExpandedWidth}
          >
            {expandedWidth ? (
              <Minimize2 className="size-3.5 text-muted-foreground" aria-hidden="true" />
            ) : (
              <Maximize2 className="size-3.5 text-muted-foreground" aria-hidden="true" />
            )}
          </Button>
          <Button
            type="button"
            id="zeus-project-rail-close"
            variant="ghost"
            size="icon-xs"
            title={t("收起右侧抽屉")}
            aria-label={t("收起右侧抽屉")}
            onClick={onCollapse ?? onToggleExpanded}
          >
            <X className="size-3.5 text-muted-foreground" aria-hidden="true" />
          </Button>
        </div>
      </div>

      {/* Tab 1: Side Chat */}
      {activeTab === "side_chat" && (
        <SideThreadPane
          sideChat={sideChat}
          projectName={activeProjectName}
          onPromoteToMain={onPromoteSideChat}
          autoFocusInput
        />
      )}

      {/* Tab 2: Diff File Tree + Viewer */}
      {activeTab === "diff" && (
        <DiffPanel
          projectSlug={projectSlug}
          projects={projects}
          expandedWidth={expandedWidth}
          refreshKey={refreshKey}
        />
      )}

      {/* Tab 3: Project Q&A Context Rail (preserved features) */}
      {activeTab === "project_qa" &&
        (!qaProjectSlug ? (
          <div className="flex min-h-0 flex-1 flex-col items-center justify-center gap-2 px-4 py-10 text-center text-xs text-muted-foreground">
            <History className="size-5 text-muted-foreground/60" aria-hidden="true" />
            <p className="m-0 font-medium text-foreground">{t("暂无关联项目上下文")}</p>
            <p className="m-0 max-w-[240px] text-2xs leading-relaxed text-muted-foreground">
              {t("发送包含 @项目 的对话或在左侧绑定项目后，同项目历史问答将自动归集到此处。")}
            </p>
          </div>
        ) : (
          <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
            {/* Quiet Project Header */}
            <div className="flex shrink-0 items-start justify-between gap-2 border-b border-border/70 bg-secondary/40 px-3.5 py-2.5">
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <h2 className="truncate font-display text-sm font-medium tracking-tight text-foreground">
                    {displayTitle}
                  </h2>
                </div>
                <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-2xs text-muted-foreground">
                  <span className="tabular-nums">
                    {t("同项目问答")} · {pairs.length} {t("轮")}
                  </span>
                  {autoPulled && (
                    <>
                      <span aria-hidden="true">·</span>
                      <span>{t("自动召回")}</span>
                    </>
                  )}
                </div>
                {routingReason && (
                  <p
                    className="mt-1 truncate text-3xs text-muted-foreground/75"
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
                  <Tag className="size-3.5 text-muted-foreground" aria-hidden="true" />
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-xs"
                  title={t("查看项目运行")}
                  aria-label={t("查看项目运行")}
                  onClick={() => onOpenRuns(qaProjectSlug)}
                >
                  <ArrowUpRight className="size-3.5 text-muted-foreground" aria-hidden="true" />
                </Button>
              </div>
            </div>

            {/* Optional spoken/voice aliases editor */}
            {editingAliases && (
              <div className="shrink-0 border-b border-border/70 bg-muted/40 px-3.5 py-2.5">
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
                    className="h-8 min-w-0 flex-1 rounded-md border border-border/80 bg-background px-2.5 text-xs text-foreground outline-none focus:border-ring focus:ring-2 focus:ring-ring/20"
                    placeholder={t("例如：船只识别, 重识别, 船舶实验")}
                    value={aliasDraft}
                    onChange={(e) => setAliasDraft(e.currentTarget.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") void handleSaveAliases();
                      if (e.key === "Escape") {
                        e.preventDefault();
                        e.stopPropagation();
                        setEditingAliases(false);
                      }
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
              <div className="flex shrink-0 items-center gap-1.5 border-b border-border/70 px-3.5 py-1.5 text-2xs text-success-foreground">
                <Check className="size-3 shrink-0 text-success" aria-hidden="true" />
                <span>{t("已保存项目语音别名")}</span>
              </div>
            )}

            {/* Compact project summary + flat alias list */}
            {(visibleSummaryExcerpt || hasVisibleAliases) && (
              <div className="shrink-0 border-b border-border/70 px-3.5 py-2.5 text-2xs text-muted-foreground">
                {visibleSummaryExcerpt && (
                  <p className="m-0 line-clamp-2 leading-relaxed">{visibleSummaryExcerpt}</p>
                )}
                {hasVisibleAliases && (
                  <div
                    className={cn(
                      "flex flex-wrap items-center gap-1.5",
                      visibleSummaryExcerpt && "mt-1.5",
                    )}
                  >
                    <span className="text-3xs text-muted-foreground/75">{t("别名")}</span>
                    <span className="text-border" aria-hidden="true">
                      ·
                    </span>
                    <span className="font-mono text-3xs text-foreground/85">
                      {data!.project.aliases!.join(" · ")}
                    </span>
                  </div>
                )}
              </div>
            )}

            {/* Chronological Q&A Stream */}
            <div className="min-h-0 flex-1 overflow-y-auto">
              {loading && !data ? (
                <div className="px-4 py-8 text-center text-xs text-muted-foreground">
                  {t("正在拉取同项目历史问答…")}
                </div>
              ) : error ? (
                <div className="mx-3.5 my-3 border-l-2 border-l-error/75 py-1 pl-2.5 text-xs text-error-foreground">
                  {error}
                </div>
              ) : pairs.length === 0 ? (
                <div className="flex flex-col items-center gap-2 px-4 py-10 text-center text-xs text-muted-foreground">
                  <MessageSquare className="size-4 text-muted-foreground/60" aria-hidden="true" />
                  <p className="m-0 max-w-[240px] leading-relaxed">
                    {t(
                      "该项目尚无历史问答记录。后续对话提及项目名称或口语别名时，问答将自动归集到此处。",
                    )}
                  </p>
                </div>
              ) : (
                <div className="flex flex-col divide-y divide-border/50">
                  {pairs.map((pair, idx) => {
                    const isLatest = idx === pairs.length - 1;
                    return (
                      <button
                        key={pair.key}
                        type="button"
                        data-rail-qa-anchor={pair.anchorMessageId}
                        onClick={() => onFocusMessage(pair.anchorMessageId, pair.threadId)}
                        className="group flex w-full cursor-pointer flex-col gap-1 px-3.5 py-2.5 text-left transition-colors hover:bg-muted/45 active:bg-muted/65"
                      >
                        <div className="flex items-center justify-between gap-2 font-mono text-3xs tabular-nums text-muted-foreground">
                          <span className="inline-flex items-center gap-1.5">
                            {isLatest && (
                              <span
                                className="size-1.5 shrink-0 rounded-full bg-foreground/70"
                                aria-hidden="true"
                              />
                            )}
                            <span>
                              #{idx + 1} · {formatShortTime(pair.createdAt)}
                            </span>
                          </span>
                          <span
                            className={cn(
                              isLatest ? "font-medium text-foreground" : "text-muted-foreground/80",
                            )}
                          >
                            {isLatest ? t("最新轮次") : `gen#${pair.generation}`}
                          </span>
                        </div>

                        {pair.user && (
                          <div className="line-clamp-2 whitespace-pre-wrap break-words text-xs font-medium leading-[1.55] text-foreground">
                            <span className="mr-1 font-normal text-muted-foreground">
                              {t("问")}：
                            </span>
                            <InlinePreviewMarkdown text={pair.user.content} />
                          </div>
                        )}

                        {pair.assistant && (
                          <div className="line-clamp-3 whitespace-pre-wrap break-words text-2xs leading-[1.6] text-muted-foreground">
                            <span className="mr-1 text-muted-foreground/80">{t("答")}：</span>
                            <InlinePreviewMarkdown text={pair.assistant.content} />
                          </div>
                        )}
                      </button>
                    );
                  })}
                </div>
              )}
            </div>

            {/* Quiet Borderless Footer Action */}
            <div className="shrink-0 border-t border-border/70 px-2.5 py-2">
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="w-full justify-start gap-2 px-2 text-xs text-muted-foreground hover:bg-muted/50 hover:text-foreground"
                onClick={() => onContinueProject(qaProjectSlug)}
              >
                <MessageSquare
                  className="size-3.5 shrink-0 text-muted-foreground"
                  aria-hidden="true"
                />
                <span className="truncate">
                  {t("锚定 @{slug} 继续提问", { slug: qaProjectSlug })}
                </span>
              </Button>
            </div>
          </div>
        ))}
    </aside>
  );
}

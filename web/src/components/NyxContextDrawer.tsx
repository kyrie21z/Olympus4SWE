/*
 * Nyx Context Vault Slide-Over Drawer (⌘K)
 * Built on T3 Code MIT Sheet/Button/Badge/ScrollArea primitives (@base-ui/react + lucide-react).
 */
import {
  AlertCircle,
  ArrowLeft,
  BookOpen,
  Check,
  FileText,
  FolderOpen,
  History,
  MoonStar,
  Pencil,
  Search,
  Sparkles,
  User,
  X,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import {
  getNyxDoc,
  getNyxStatus,
  listNyxDocs,
  listNyxOverrides,
  searchNyxContext,
  updateNyxProfile,
  type NyxContextStatusResponse,
  type NyxDocResponse,
  type NyxDocSummary,
  type NyxOverrideEntryView,
  type NyxSearchHitView,
} from "../api/zeusClient";
import { useT } from "../i18n";
import { cn } from "../lib/cn";
import type { NyxOpenRequest } from "./ZeusShell";
import { UiBadge } from "./ui/badge";
import { Button } from "./ui/button";
import { ScrollArea } from "./ui/scroll-area";
import { Sheet, SheetFooter, SheetHeader, SheetPopup, SheetTitle } from "./ui/sheet";
import { StatusDot } from "./ui/status-dot";

export type NyxTab = "profile" | "projects" | "lessons" | "search";

export interface NyxContextDrawerProps {
  open: boolean;
  request?: NyxOpenRequest | null;
  onClose: () => void;
  onBackToZeus?: () => void;
}

function resolveHitTarget(hit: NyxSearchHitView): {
  kind: NyxDocSummary["kind"];
  slug?: string;
} | null {
  const rawKind =
    typeof hit.metadata?.kind === "string" ? hit.metadata.kind.toLowerCase() : "";
  const docId = hit.doc_id || "";

  if (rawKind === "profile" || docId === "profile" || hit.rel_path.endsWith("profile.md")) {
    return { kind: "profile" };
  }
  if (rawKind === "handoff" || docId === "handoff" || hit.rel_path.endsWith("handoff.md")) {
    return { kind: "handoff" };
  }
  if (rawKind === "project" || docId.startsWith("project:")) {
    const slug =
      docId.replace(/^project:/i, "").trim() ||
      hit.rel_path.replace(/^.*projects\//, "").replace(/\.md$/i, "");
    return slug ? { kind: "project", slug } : null;
  }
  if (rawKind === "lesson" || docId.startsWith("lesson:")) {
    const slug =
      docId.replace(/^lesson:/i, "").trim() ||
      hit.rel_path.replace(/^.*lessons\//, "").replace(/\.md$/i, "");
    return slug ? { kind: "lesson", slug } : null;
  }
  return null;
}

function parseDocRef(ref: string): { kind: NyxDocSummary["kind"]; slug?: string } | null {
  const withoutHash = ref.trim().split("#", 1)[0].trim();
  if (!withoutHash) return null;
  if (/^lesson:/i.test(withoutHash)) {
    const slug = withoutHash.replace(/^lesson:/i, "").replace(/\.md$/i, "").trim();
    return slug ? { kind: "lesson", slug } : null;
  }
  if (/^project:/i.test(withoutHash)) {
    const slug = withoutHash.replace(/^project:/i, "").replace(/\.md$/i, "").trim();
    return slug ? { kind: "project", slug } : null;
  }
  const cleaned = withoutHash.replace(/^context\//, "");
  if (cleaned === "profile.md" || cleaned === "profile") return { kind: "profile" };
  if (cleaned === "handoff.md" || cleaned === "handoff") return { kind: "handoff" };
  if (cleaned.startsWith("projects/")) {
    const slug = cleaned.slice("projects/".length).replace(/\.md$/i, "").trim();
    return slug ? { kind: "project", slug } : null;
  }
  if (cleaned.startsWith("lessons/")) {
    const slug = cleaned.slice("lessons/".length).replace(/\.md$/i, "").trim();
    return slug ? { kind: "lesson", slug } : null;
  }
  return null;
}

export function NyxContextDrawer({
  open,
  request,
  onClose,
  onBackToZeus,
}: NyxContextDrawerProps) {
  const t = useT();
  const [tab, setTab] = useState<NyxTab>("profile");
  const [status, setStatus] = useState<NyxContextStatusResponse | null>(null);
  const [docs, setDocs] = useState<NyxDocSummary[]>([]);
  const [overrides, setOverrides] = useState<NyxOverrideEntryView[]>([]);

  const [profileDoc, setProfileDoc] = useState<NyxDocResponse | null>(null);
  const [handoffDoc, setHandoffDoc] = useState<NyxDocResponse | null>(null);
  const [editingProfile, setEditingProfile] = useState(false);
  const [profileDraft, setProfileDraft] = useState("");
  const [savingProfile, setSavingProfile] = useState(false);
  const [profileSavedNotice, setProfileSavedNotice] = useState(false);

  const [selectedProjectSlug, setSelectedProjectSlug] = useState<string | null>(null);
  const [selectedProjectDoc, setSelectedProjectDoc] = useState<NyxDocResponse | null>(null);

  const [selectedLessonSlug, setSelectedLessonSlug] = useState<string | null>(null);
  const [selectedLessonDoc, setSelectedLessonDoc] = useState<NyxDocResponse | null>(null);

  const [searchQuery, setSearchQuery] = useState("");
  const [searchSources, setSearchSources] = useState<Record<"memory" | "transcripts", boolean>>({
    memory: true,
    transcripts: true,
  });
  const [searchHits, setSearchHits] = useState<NyxSearchHitView[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadBase = useCallback(async () => {
    setError(null);
    try {
      const [statusRes, docsRes, profileRes, handoffRes, overridesRes] = await Promise.all([
        getNyxStatus(),
        listNyxDocs(),
        getNyxDoc("profile"),
        getNyxDoc("handoff"),
        listNyxOverrides(),
      ]);
      setStatus(statusRes);
      setDocs(docsRes.docs);
      setProfileDoc(profileRes);
      setProfileDraft(profileRes.content);
      setHandoffDoc(handoffRes);
      setOverrides(overridesRes.overrides);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("加载 Nyx 上下文状态失败"));
    }
  }, [t]);

  const openProjectDoc = useCallback(
    async (slug: string) => {
      setSelectedProjectSlug(slug);
      setError(null);
      try {
        const doc = await getNyxDoc("project", slug);
        setSelectedProjectDoc(doc);
      } catch (err) {
        setError(err instanceof Error ? err.message : t("读取 Nyx 文档失败"));
      }
    },
    [t],
  );

  const openLessonDoc = useCallback(
    async (slug: string) => {
      setSelectedLessonSlug(slug);
      setError(null);
      try {
        const doc = await getNyxDoc("lesson", slug);
        setSelectedLessonDoc(doc);
      } catch (err) {
        setError(err instanceof Error ? err.message : t("读取 Nyx 文档失败"));
      }
    },
    [t],
  );

  const runSearch = useCallback(
    async (
      query: string,
      sourcesMap: Record<"memory" | "transcripts", boolean> = searchSources,
    ) => {
      const cleaned = query.trim();
      if (!cleaned) {
        setSearchHits([]);
        return;
      }
      const activeSources: ("memory" | "transcripts")[] = [];
      if (sourcesMap.memory) activeSources.push("memory");
      if (sourcesMap.transcripts) activeSources.push("transcripts");
      if (activeSources.length === 0) activeSources.push("memory");

      setSearching(true);
      setError(null);
      try {
        const res = await searchNyxContext({
          query: cleaned,
          sources: activeSources,
          limit: 12,
        });
        setSearchHits(res.hits);
      } catch (err) {
        setError(err instanceof Error ? err.message : t("检索 Nyx 上下文失败"));
      } finally {
        setSearching(false);
      }
    },
    [searchSources, t],
  );

  useEffect(() => {
    if (!open) return;
    setEditingProfile(false);
    setProfileSavedNotice(false);
    void loadBase();

    if (request?.docRef) {
      const parsed = parseDocRef(request.docRef);
      if (parsed?.kind === "profile" || parsed?.kind === "handoff") {
        setTab("profile");
      } else if (parsed?.kind === "project" && parsed.slug) {
        setTab("projects");
        void openProjectDoc(parsed.slug);
      } else if (parsed?.kind === "lesson" && parsed.slug) {
        setTab("lessons");
        void openLessonDoc(parsed.slug);
      }
    } else if (request?.tab) {
      setTab(request.tab);
      if (request.tab === "search" && request.searchQuery) {
        setSearchQuery(request.searchQuery);
        void runSearch(request.searchQuery, { memory: true, transcripts: true });
      }
    }
  }, [open, request, loadBase, openProjectDoc, openLessonDoc, runSearch]);

  const projectDocs = docs.filter((doc) => doc.kind === "project");
  const lessonDocs = docs.filter((doc) => doc.kind === "lesson");

  useEffect(() => {
    if (!open) return;
    if (tab === "projects" && !selectedProjectSlug && projectDocs.length > 0) {
      void openProjectDoc(projectDocs[0].slug);
    }
    if (tab === "lessons" && !selectedLessonSlug && lessonDocs.length > 0) {
      void openLessonDoc(lessonDocs[0].slug);
    }
  }, [
    open,
    tab,
    selectedProjectSlug,
    selectedLessonSlug,
    projectDocs,
    lessonDocs,
    openProjectDoc,
    openLessonDoc,
  ]);

  async function handleSaveProfile() {
    setSavingProfile(true);
    setError(null);
    setProfileSavedNotice(false);
    try {
      const updated = await updateNyxProfile(profileDraft, "replace");
      setProfileDoc(updated);
      setEditingProfile(false);
      setProfileSavedNotice(true);
      const nextStatus = await getNyxStatus();
      setStatus(nextStatus);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("保存 profile.md 失败"));
    } finally {
      setSavingProfile(false);
    }
  }

  function handleOpenSearchHit(hit: NyxSearchHitView) {
    const target = resolveHitTarget(hit);
    if (!target) return;
    if (target.kind === "profile" || target.kind === "handoff") {
      setTab("profile");
      return;
    }
    if (target.kind === "project" && target.slug) {
      setTab("projects");
      void openProjectDoc(target.slug);
      return;
    }
    if (target.kind === "lesson" && target.slug) {
      setTab("lessons");
      void openLessonDoc(target.slug);
    }
  }

  const verifyOk = status?.verify.ok ?? true;
  const issueCount = status?.verify.issue_count ?? 0;

  return (
    <Sheet
      open={open}
      onOpenChange={(nextOpen) => {
        if (!nextOpen) onClose();
      }}
    >
      {open && (
        <SheetPopup
          id="nyx-context-drawer"
          side="right"
          aria-label={t("Nyx 上下文 Vault")}
          className="nyx-drawer"
        >
          <SheetHeader>
            <div className="flex min-w-0 items-center gap-2">
              <div className="inline-flex size-6 shrink-0 items-center justify-center rounded-md border border-border bg-secondary text-foreground">
                <BookOpen className="size-3.5" />
              </div>
              <SheetTitle className="truncate">{t("Nyx 上下文 Vault")}</SheetTitle>
              <UiBadge
                id="nyx-verify-badge"
                size="sm"
                variant={verifyOk ? "success" : "warning"}
                data-ok={verifyOk ? "true" : "false"}
              >
                <StatusDot tone={verifyOk ? "ok" : "warn"} className="size-1.5" />
                <span>
                  {verifyOk ? t("校验通过") : t("{count} 项问题", { count: issueCount })}
                </span>
              </UiBadge>
            </div>
            <Button
              type="button"
              id="nyx-drawer-close"
              variant="ghost"
              size="icon-sm"
              aria-label={t("关闭")}
              onClick={onClose}
            >
              <X className="size-4" />
            </Button>
          </SheetHeader>

          {status?.vault_root && (
            <div
              className="flex items-center gap-1.5 border-b border-border/70 bg-secondary/40 px-4 py-1.5 font-mono text-2xs text-muted-foreground"
              id="nyx-vault-root"
              title={status.vault_root}
            >
              <FolderOpen className="size-3 shrink-0" />
              <span className="truncate">{status.vault_root}</span>
            </div>
          )}

          <div className="border-b border-border/80 px-4 py-2.5">
            <nav
              className="flex items-center gap-1 rounded-lg bg-secondary/80 p-1"
              role="tablist"
              aria-label={t("Nyx 上下文 Vault")}
            >
              {(
                [
                  ["profile", t("Profile"), User],
                  ["projects", t("项目"), FolderOpen],
                  ["lessons", t("Lessons"), BookOpen],
                  ["search", t("检索 / Dream"), Search],
                ] as const
              ).map(([id, label, Icon]) => {
                const active = tab === id;
                return (
                  <button
                    key={id}
                    type="button"
                    role="tab"
                    aria-selected={active}
                    className={cn(
                      "inline-flex h-7 flex-auto cursor-pointer items-center justify-center gap-1.5 rounded-md px-2 text-xs font-medium whitespace-nowrap transition-all outline-none focus-visible:ring-2 focus-visible:ring-ring",
                      active
                        ? "bg-card text-foreground shadow-2xs"
                        : "text-muted-foreground hover:text-foreground",
                    )}
                    data-nyx-tab={id}
                    data-active={active ? "true" : "false"}
                    onClick={() => setTab(id)}
                  >
                    <Icon className="size-3.5 shrink-0" />
                    <span className="truncate">{label}</span>
                  </button>
                );
              })}
            </nav>
          </div>

          {error && (
            <div
              className="mx-4 mt-3 flex items-start gap-2 rounded-lg border border-error/30 bg-error-surface px-3 py-2 text-xs text-error-foreground"
              role="alert"
            >
              <AlertCircle className="mt-0.5 size-3.5 shrink-0" />
              <span>{error}</span>
            </div>
          )}

          <ScrollArea className="flex-1">
            <div className="flex flex-col gap-4 p-4">
              {tab === "profile" && (
                <div className="flex flex-col gap-4" id="nyx-panel-profile">
                  <section className="overflow-hidden rounded-xl border border-border bg-background">
                    <header className="flex items-center justify-between gap-2 border-b border-border/80 bg-card/60 px-3.5 py-2.5">
                      <div className="flex min-w-0 items-center gap-2">
                        <FileText className="size-3.5 shrink-0 text-muted-foreground" />
                        <strong className="truncate font-mono text-xs font-medium text-foreground">
                          context/profile.md
                        </strong>
                        <UiBadge size="sm" variant="secondary">
                          {t("本地文件")}
                        </UiBadge>
                      </div>
                      <div className="flex items-center gap-1.5">
                        {!editingProfile ? (
                          <Button
                            type="button"
                            id="nyx-profile-edit"
                            variant="outline"
                            size="xs"
                            onClick={() => {
                              setProfileDraft(profileDoc?.content ?? "");
                              setEditingProfile(true);
                              setProfileSavedNotice(false);
                            }}
                          >
                            <Pencil className="size-3" />
                            <span>{t("编辑")}</span>
                          </Button>
                        ) : (
                          <>
                            <Button
                              type="button"
                              variant="ghost"
                              size="xs"
                              onClick={() => setEditingProfile(false)}
                            >
                              {t("取消")}
                            </Button>
                            <Button
                              type="button"
                              id="nyx-profile-save"
                              variant="default"
                              size="xs"
                              disabled={savingProfile}
                              onClick={() => void handleSaveProfile()}
                            >
                              {savingProfile ? t("保存中…") : t("保存")}
                            </Button>
                          </>
                        )}
                      </div>
                    </header>

                    {profileSavedNotice && (
                      <div
                        className="flex items-center gap-1.5 border-b border-success/20 bg-success-surface px-3.5 py-1.5 text-xs text-success-foreground"
                        role="status"
                      >
                        <Check className="size-3.5" />
                        <span>{t("已保存 profile.md")}</span>
                      </div>
                    )}

                    {editingProfile ? (
                      <div className="p-3">
                        <textarea
                          id="nyx-profile-editor"
                          className="block w-full resize-y rounded-lg border border-border bg-card p-3 font-mono text-xs leading-relaxed text-foreground outline-none focus:border-ring focus:ring-2 focus:ring-ring/20"
                          rows={10}
                          value={profileDraft}
                          onChange={(e) => setProfileDraft(e.currentTarget.value)}
                        />
                      </div>
                    ) : profileDoc?.content ? (
                      <div className="p-3">
                        <pre
                          className="m-0 max-h-72 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-border/60 bg-muted/35 p-3 font-mono text-xs leading-relaxed text-foreground/90"
                          id="nyx-profile-content"
                        >
                          {profileDoc.content}
                        </pre>
                      </div>
                    ) : (
                      <p className="p-3.5 text-xs text-muted-foreground">
                        {t("尚未创建 profile.md，点击编辑可立即创建。")}
                      </p>
                    )}
                  </section>

                  <section className="overflow-hidden rounded-xl border border-border bg-background">
                    <header className="flex items-center justify-between gap-2 border-b border-border/80 bg-card/60 px-3.5 py-2.5">
                      <div className="flex min-w-0 items-center gap-2">
                        <History className="size-3.5 shrink-0 text-muted-foreground" />
                        <strong className="truncate font-mono text-xs font-medium text-foreground">
                          context/handoff.md
                        </strong>
                      </div>
                      <UiBadge size="sm" variant="muted">
                        {t("最近交接摘要（只读）")}
                      </UiBadge>
                    </header>
                    {handoffDoc?.content ? (
                      <div className="p-3">
                        <pre className="m-0 max-h-60 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-border/60 bg-muted/35 p-3 font-mono text-xs leading-relaxed text-foreground/90">
                          {handoffDoc.content}
                        </pre>
                      </div>
                    ) : (
                      <p className="p-3.5 text-xs text-muted-foreground">
                        {t("暂无 handoff.md")}
                      </p>
                    )}
                  </section>
                </div>
              )}

              {tab === "projects" && (
                <div className="flex flex-col gap-3.5" id="nyx-panel-projects">
                  {projectDocs.length === 0 ? (
                    <p className="rounded-xl border border-dashed border-border p-6 text-center text-xs text-muted-foreground">
                      {t("暂无项目上下文文档。")}
                    </p>
                  ) : (
                    <>
                      <ul className="m-0 flex list-none flex-col gap-1 p-0">
                        {projectDocs.map((doc) => {
                          const active = selectedProjectSlug === doc.slug;
                          return (
                            <li key={doc.slug}>
                              <button
                                type="button"
                                className={cn(
                                  "flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg border px-3 py-2 text-left text-xs transition-colors",
                                  active
                                    ? "border-primary/40 bg-primary/[0.05] text-foreground"
                                    : "border-border/70 bg-background text-foreground hover:bg-accent/60",
                                )}
                                data-project-doc={doc.slug}
                                data-active={active ? "true" : "false"}
                                onClick={() => void openProjectDoc(doc.slug)}
                              >
                                <span className="truncate font-medium">{doc.title || doc.slug}</span>
                                <span className="shrink-0 font-mono text-2xs text-muted-foreground">
                                  {doc.rel_path}
                                </span>
                              </button>
                            </li>
                          );
                        })}
                      </ul>
                      {selectedProjectDoc && (
                        <section className="overflow-hidden rounded-xl border border-border bg-background">
                          <header className="flex items-center justify-between gap-2 border-b border-border/80 bg-card/60 px-3.5 py-2.5">
                            <strong className="truncate font-mono text-xs font-medium text-foreground">
                              {selectedProjectDoc.doc.rel_path}
                            </strong>
                            <UiBadge size="sm" variant="secondary">
                              {t("本地文件")}
                            </UiBadge>
                          </header>
                          <div className="p-3">
                            <pre
                              className="m-0 max-h-96 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-border/60 bg-muted/35 p-3 font-mono text-xs leading-relaxed text-foreground/90"
                              id="nyx-project-content"
                            >
                              {selectedProjectDoc.content}
                            </pre>
                          </div>
                        </section>
                      )}
                    </>
                  )}
                </div>
              )}

              {tab === "lessons" && (
                <div className="flex flex-col gap-3.5" id="nyx-panel-lessons">
                  {lessonDocs.length === 0 ? (
                    <p className="rounded-xl border border-dashed border-border p-6 text-center text-xs text-muted-foreground">
                      {t("暂无 Lesson 记录。")}
                    </p>
                  ) : (
                    <>
                      <ul className="m-0 flex list-none flex-col gap-1 p-0">
                        {lessonDocs.map((doc) => {
                          const retired = doc.status === "retired";
                          const active = selectedLessonSlug === doc.slug;
                          return (
                            <li key={doc.slug}>
                              <button
                                type="button"
                                className={cn(
                                  "flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg border px-3 py-2 text-left text-xs transition-colors",
                                  active
                                    ? "border-primary/40 bg-primary/[0.05] text-foreground"
                                    : "border-border/70 bg-background text-foreground hover:bg-accent/60",
                                )}
                                data-lesson-doc={doc.slug}
                                data-active={active ? "true" : "false"}
                                onClick={() => void openLessonDoc(doc.slug)}
                              >
                                <span className="truncate font-medium">{doc.title || doc.slug}</span>
                                <UiBadge
                                  size="sm"
                                  variant={retired ? "muted" : "success"}
                                  data-retired={retired ? "true" : "false"}
                                >
                                  {retired ? t("已退役") : t("活跃")}
                                </UiBadge>
                              </button>
                            </li>
                          );
                        })}
                      </ul>
                      {selectedLessonDoc && (
                        <section className="overflow-hidden rounded-xl border border-border bg-background">
                          <header className="flex items-center justify-between gap-2 border-b border-border/80 bg-card/60 px-3.5 py-2.5">
                            <strong className="truncate font-mono text-xs font-medium text-foreground">
                              {selectedLessonDoc.doc.rel_path}
                            </strong>
                            <UiBadge
                              size="sm"
                              variant={selectedLessonDoc.doc.status === "retired" ? "muted" : "success"}
                              data-retired={
                                selectedLessonDoc.doc.status === "retired" ? "true" : "false"
                              }
                            >
                              {selectedLessonDoc.doc.status === "retired"
                                ? t("已退役")
                                : t("活跃")}
                            </UiBadge>
                          </header>
                          <div className="p-3">
                            <pre
                              className="m-0 max-h-96 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-border/60 bg-muted/35 p-3 font-mono text-xs leading-relaxed text-foreground/90"
                              id="nyx-lesson-content"
                            >
                              {selectedLessonDoc.content}
                            </pre>
                          </div>
                        </section>
                      )}
                    </>
                  )}
                </div>
              )}

              {tab === "search" && (
                <div className="flex flex-col gap-4" id="nyx-panel-search">
                  <form
                    className="flex flex-col gap-2.5 rounded-xl border border-border bg-background p-3"
                    onSubmit={(e) => {
                      e.preventDefault();
                      void runSearch(searchQuery);
                    }}
                  >
                    <div className="flex items-center gap-2">
                      <div className="relative flex-1">
                        <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
                        <input
                          type="search"
                          id="nyx-search-input"
                          className="h-8 w-full rounded-lg border border-border bg-card pr-3 pl-8 text-xs text-foreground outline-none transition-colors placeholder:text-muted-foreground focus:border-ring focus:ring-2 focus:ring-ring/20"
                          value={searchQuery}
                          placeholder={t("三路混合检索（FTS5 + grep + vector）…")}
                          onChange={(e) => setSearchQuery(e.currentTarget.value)}
                        />
                      </div>
                      <Button
                        type="submit"
                        id="nyx-search-submit"
                        variant="default"
                        size="sm"
                        disabled={searching}
                      >
                        {t("检索")}
                      </Button>
                    </div>

                    <div className="flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
                      <span>{t("检索范围：")}</span>
                      <label className="inline-flex cursor-pointer items-center gap-1.5 select-none">
                        <input
                          type="checkbox"
                          className="size-3.5 rounded border-input accent-primary"
                          checked={searchSources.memory}
                          onChange={(e) =>
                            setSearchSources((prev) => ({
                              ...prev,
                              memory: e.currentTarget.checked,
                            }))
                          }
                        />
                        <span>{t("记忆文档")}</span>
                      </label>
                      <label className="inline-flex cursor-pointer items-center gap-1.5 select-none">
                        <input
                          type="checkbox"
                          className="size-3.5 rounded border-input accent-primary"
                          checked={searchSources.transcripts}
                          onChange={(e) =>
                            setSearchSources((prev) => ({
                              ...prev,
                              transcripts: e.currentTarget.checked,
                            }))
                          }
                        />
                        <span>{t("会话记录")}</span>
                      </label>
                    </div>
                  </form>

                  {searchHits !== null && (
                    <section className="flex flex-col gap-2">
                      {searchHits.length === 0 ? (
                        <p className="text-xs text-muted-foreground">{t("无匹配结果")}</p>
                      ) : (
                        <ul className="m-0 flex list-none flex-col gap-2 p-0" id="nyx-search-hits">
                          {searchHits.map((hit) => {
                            const clickable = Boolean(resolveHitTarget(hit));
                            return (
                              <li key={`${hit.source}:${hit.doc_id}:${hit.rel_path}`}>
                                <button
                                  type="button"
                                  className={cn(
                                    "nyx-hit-card flex w-full flex-col gap-1 rounded-xl border border-border bg-background p-3 text-left transition-colors",
                                    clickable
                                      ? "cursor-pointer hover:border-input hover:bg-accent/50"
                                      : "cursor-default opacity-80",
                                  )}
                                  disabled={!clickable}
                                  onClick={() => handleOpenSearchHit(hit)}
                                >
                                  <div className="flex items-center justify-between gap-2">
                                    <strong className="truncate text-xs font-semibold text-foreground">
                                      {hit.title || hit.doc_id}
                                    </strong>
                                    <UiBadge size="sm" variant="info" className="font-mono">
                                      {(hit.matched_modes || []).join(" + ") || hit.source}
                                    </UiBadge>
                                  </div>
                                  <div className="truncate font-mono text-2xs text-muted-foreground">
                                    {hit.rel_path}
                                  </div>
                                  {hit.snippet && (
                                    <p className="line-clamp-3 text-xs leading-relaxed text-muted-foreground">
                                      {hit.snippet}
                                    </p>
                                  )}
                                </button>
                              </li>
                            );
                          })}
                        </ul>
                      )}
                    </section>
                  )}

                  <section className="flex flex-col gap-2">
                    <h3 className="flex items-center gap-1.5 text-3xs font-semibold uppercase tracking-wider text-muted-foreground">
                      <MoonStar className="size-3" />
                      <span>{t("Dream 巩固报告")}</span>
                    </h3>
                    {(status?.recent_dreams ?? []).length === 0 ? (
                      <p className="text-xs text-muted-foreground">{t("暂无 Dream 巩固报告。")}</p>
                    ) : (
                      <ul className="m-0 flex list-none flex-col gap-2 p-0">
                        {(status?.recent_dreams ?? []).map((dream) => (
                          <li
                            key={dream.dream_id}
                            className="flex flex-col gap-1.5 rounded-xl border border-border bg-background p-3"
                          >
                            <div className="flex items-center justify-between gap-2">
                              <strong className="font-mono text-xs font-semibold text-foreground">
                                {dream.dream_id}
                              </strong>
                              <UiBadge size="sm" variant="secondary">
                                {dream.status}
                              </UiBadge>
                            </div>
                            <p className="text-xs leading-relaxed text-muted-foreground">
                              {dream.summary}
                            </p>
                            <div className="font-mono text-2xs text-muted-foreground tabular-nums">
                              {t("已处理 {overrides} 条覆盖 · 新增 {created} · 更新 {updated}", {
                                overrides: dream.overrides_processed,
                                created: dream.lessons_created,
                                updated: dream.lessons_updated,
                              })}
                            </div>
                          </li>
                        ))}
                      </ul>
                    )}
                  </section>

                  <section className="flex flex-col gap-2">
                    <h3 className="flex items-center gap-1.5 text-3xs font-semibold uppercase tracking-wider text-muted-foreground">
                      <Sparkles className="size-3" />
                      <span>{t("裁决覆盖审计（overrides.jsonl）")}</span>
                    </h3>
                    {overrides.length === 0 ? (
                      <p className="text-xs text-muted-foreground">{t("暂无裁决覆盖记录。")}</p>
                    ) : (
                      <ul className="m-0 flex list-none flex-col gap-2 p-0">
                        {overrides.map((entry) => (
                          <li
                            key={entry.override_id}
                            className="flex flex-col gap-1 rounded-xl border border-border bg-background p-3"
                          >
                            <div className="flex items-center justify-between gap-2">
                              <strong className="font-mono text-xs font-semibold text-foreground">
                                {entry.escalation_id}
                              </strong>
                              <UiBadge
                                size="sm"
                                variant={entry.processed ? "success" : "warning"}
                                data-processed={entry.processed ? "true" : "false"}
                              >
                                {entry.processed ? t("已巩固") : t("待巩固")}
                              </UiBadge>
                            </div>
                            <p className="text-xs text-foreground/90">
                              {entry.original_ruling} → {entry.user_override}
                            </p>
                            {entry.reason && (
                              <div className="text-2xs text-muted-foreground">{entry.reason}</div>
                            )}
                          </li>
                        ))}
                      </ul>
                    )}
                  </section>
                </div>
              )}
            </div>
          </ScrollArea>

          {onBackToZeus && (
            <SheetFooter>
              <Button
                type="button"
                variant="default"
                size="sm"
                onClick={() => {
                  onClose();
                  onBackToZeus();
                }}
              >
                <ArrowLeft className="size-3.5" />
                <span>{t("回到 Zeus")}</span>
              </Button>
            </SheetFooter>
          )}
        </SheetPopup>
      )}
    </Sheet>
  );
}

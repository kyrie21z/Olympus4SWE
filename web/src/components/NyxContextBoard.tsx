/*
 * Nyx Full-Page Sticky-Notes Board (/context)
 * Tactile memory cards (profile, handoff, project docs, lessons) with inline editing,
 * sticky-note creation/editing, hybrid search, and Dream/override audit view.
 */
import {
  AlertCircle,
  BookOpen,
  FileText,
  FolderOpen,
  History,
  MoonStar,
  Pencil,
  Pin,
  Plus,
  Search,
  Sparkles,
  StickyNote,
  Tag,
  X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";

import {
  getNyxDoc,
  getNyxStatus,
  listNyxDocs,
  listNyxOverrides,
  searchNyxContext,
  updateNyxProfile,
  updateNyxProject,
  upsertNyxLesson,
  type NyxContextStatusResponse,
  type NyxDocResponse,
  type NyxDocSummary,
  type NyxOverrideEntryView,
  type NyxSearchHitView,
} from "../api/zeusClient";
import { useT } from "../i18n";
import { cn } from "../lib/cn";
import { Button } from "./ui/button";
import { StatusDot } from "./ui/status-dot";

type FilterKind = "all" | "pinned" | "projects" | "lessons" | "history";

export interface NyxContextBoardProps {
  initialDocRef?: string;
  initialSearchQuery?: string;
  onConsumeDeepLink?: () => void;
}

function parseDocRef(ref: string): { kind: NyxDocSummary["kind"]; slug?: string } | null {
  const cleaned = ref.trim().split("#")[0].trim();
  if (!cleaned) return null;
  if (cleaned === "profile.md" || cleaned === "profile" || cleaned.endsWith("/profile.md")) {
    return { kind: "profile" };
  }
  if (cleaned === "handoff.md" || cleaned === "handoff" || cleaned.endsWith("/handoff.md")) {
    return { kind: "handoff" };
  }
  if (cleaned.startsWith("lesson:")) {
    return { kind: "lesson", slug: cleaned.slice("lesson:".length).trim() };
  }
  const lessonPath = cleaned.match(/(?:^|\/)lessons\/([^/]+?)(?:\.md)?$/);
  if (lessonPath) {
    return { kind: "lesson", slug: lessonPath[1] };
  }
  if (cleaned.startsWith("project:")) {
    return { kind: "project", slug: cleaned.slice("project:".length).trim() };
  }
  const projectPath = cleaned.match(/(?:^|\/)projects\/([^/]+?)(?:\.md)?$/);
  if (projectPath) {
    return { kind: "project", slug: projectPath[1] };
  }
  return null;
}

function extractLessonBody(markdown: string): string {
  const withoutFm = markdown.replace(/^---\s*\n[\s\S]*?\n---\s*\n?/, "").trim();
  return withoutFm;
}

function formatUpdatedDate(raw: string | null | undefined): string {
  if (!raw) return "";
  if (raw.length >= 10) return raw.slice(0, 10);
  return raw;
}

export function NyxContextBoard({
  initialDocRef,
  initialSearchQuery,
  onConsumeDeepLink,
}: NyxContextBoardProps) {
  const t = useT();
  const [filter, setFilter] = useState<FilterKind>("all");
  const [status, setStatus] = useState<NyxContextStatusResponse | null>(null);
  const [docs, setDocs] = useState<NyxDocSummary[]>([]);
  const [overrides, setOverrides] = useState<NyxOverrideEntryView[]>([]);
  const [profileDoc, setProfileDoc] = useState<NyxDocResponse | null>(null);
  const [handoffDoc, setHandoffDoc] = useState<NyxDocResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Inline Profile editing on the pinned gold note card
  const [editingProfile, setEditingProfile] = useState(false);
  const [profileDraft, setProfileDraft] = useState("");
  const [savingProfile, setSavingProfile] = useState(false);
  const [profileSavedNotice, setProfileSavedNotice] = useState(false);

  // Hybrid search
  const [searchQuery, setSearchQuery] = useState("");
  const [searchSubmitted, setSearchSubmitted] = useState("");
  const [searchHits, setSearchHits] = useState<NyxSearchHitView[]>([]);
  const [searching, setSearching] = useState(false);

  // Focused note reader / editor modal
  const [activeDoc, setActiveDoc] = useState<NyxDocResponse | null>(null);
  const [loadingDoc, setLoadingDoc] = useState(false);
  const [editingActiveDoc, setEditingActiveDoc] = useState(false);
  const [projectDraft, setProjectDraft] = useState("");
  const [savingDoc, setSavingDoc] = useState(false);

  // Create or edit Lesson sticky note modal
  const [noteModalOpen, setNoteModalOpen] = useState(false);
  const [editingLessonId, setEditingLessonId] = useState<string | null>(null);
  const [noteTitle, setNoteTitle] = useState("");
  const [noteTrigger, setNoteTrigger] = useState("");
  const [noteRule, setNoteRule] = useState("");
  const [noteBody, setNoteBody] = useState("");
  const [noteTags, setNoteTags] = useState("");
  const [noteProjectSlug, setNoteProjectSlug] = useState("");
  const [savingNote, setSavingNote] = useState(false);

  const loadAll = useCallback(async () => {
    setLoading(true);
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
      setHandoffDoc(handoffRes);
      setOverrides(overridesRes.overrides);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("加载 Nyx 记忆便签失败"));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  useEffect(() => {
    if (!activeDoc && !noteModalOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setActiveDoc(null);
        setNoteModalOpen(false);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [activeDoc, noteModalOpen]);

  const openFullDoc = useCallback(
    async (kind: NyxDocSummary["kind"], slug?: string) => {
      setLoadingDoc(true);
      setError(null);
      setEditingActiveDoc(false);
      try {
        const res = await getNyxDoc(kind, slug);
        setActiveDoc(res);
        setProjectDraft(res.content);
      } catch (err) {
        setError(err instanceof Error ? err.message : t("读取便签详情失败"));
      } finally {
        setLoadingDoc(false);
      }
    },
    [t],
  );

  const runSearch = useCallback(
    async (query: string) => {
      const cleaned = query.trim();
      setSearchSubmitted(cleaned);
      if (!cleaned) {
        setSearchHits([]);
        return;
      }
      setSearching(true);
      setError(null);
      try {
        const res = await searchNyxContext({ query: cleaned, include_retired: true });
        setSearchHits(res.hits);
      } catch (err) {
        setError(err instanceof Error ? err.message : t("检索 Nyx 记忆失败"));
      } finally {
        setSearching(false);
      }
    },
    [t],
  );

  // Consume deep-link requests (from Escalation grounding refs or /recall)
  useEffect(() => {
    if (initialSearchQuery) {
      setSearchQuery(initialSearchQuery);
      void runSearch(initialSearchQuery);
      onConsumeDeepLink?.();
      return;
    }
    if (initialDocRef) {
      const parsed = parseDocRef(initialDocRef);
      if (parsed) {
        if (parsed.kind === "profile") {
          setFilter("all");
        } else if (parsed.kind === "handoff") {
          void openFullDoc("handoff");
        } else if (parsed.slug) {
          void openFullDoc(parsed.kind, parsed.slug);
        }
      }
      onConsumeDeepLink?.();
    }
  }, [initialDocRef, initialSearchQuery, onConsumeDeepLink, openFullDoc, runSearch]);

  const projectDocs = useMemo(() => docs.filter((d) => d.kind === "project"), [docs]);
  const lessonDocs = useMemo(() => docs.filter((d) => d.kind === "lesson"), [docs]);

  async function handleSaveProfile() {
    setSavingProfile(true);
    setError(null);
    try {
      const updated = await updateNyxProfile(profileDraft, "replace");
      setProfileDoc(updated);
      setEditingProfile(false);
      setProfileSavedNotice(true);
      window.setTimeout(() => setProfileSavedNotice(false), 2200);
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("保存 profile.md 失败"));
    } finally {
      setSavingProfile(false);
    }
  }

  async function handleSaveProjectDoc() {
    if (!activeDoc || activeDoc.doc.kind !== "project") return;
    setSavingDoc(true);
    setError(null);
    try {
      const updated = await updateNyxProject(activeDoc.doc.slug, projectDraft, "replace");
      setActiveDoc(updated);
      setEditingActiveDoc(false);
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("保存项目记忆失败"));
    } finally {
      setSavingDoc(false);
    }
  }

  function openCreateNoteModal() {
    setEditingLessonId(null);
    setNoteTitle("");
    setNoteTrigger("");
    setNoteRule("");
    setNoteBody("");
    setNoteTags("");
    setNoteProjectSlug("");
    setNoteModalOpen(true);
  }

  function openEditLessonModal(docRes: NyxDocResponse) {
    setEditingLessonId(docRes.doc.slug);
    setNoteTitle(docRes.doc.title);
    setNoteTrigger(docRes.doc.trigger ?? "");
    setNoteRule(docRes.doc.rule ?? "");
    setNoteBody(extractLessonBody(docRes.content));
    setNoteTags((docRes.doc.tags ?? []).join(", "));
    setNoteProjectSlug(docRes.doc.project_slug ?? "");
    setActiveDoc(null);
    setNoteModalOpen(true);
  }

  async function handleSubmitNote(e: React.FormEvent) {
    e.preventDefault();
    const cleanTitle = noteTitle.trim();
    if (!cleanTitle) return;
    setSavingNote(true);
    setError(null);
    try {
      const parsedTags = noteTags
        .split(/[,，]/)
        .map((s) => s.trim())
        .filter(Boolean);
      const saved = await upsertNyxLesson({
        lesson_id: editingLessonId,
        title: cleanTitle,
        trigger: noteTrigger.trim(),
        rule: noteRule.trim(),
        body: noteBody.trim(),
        project_slug: noteProjectSlug.trim() || null,
        tags: parsedTags,
      });
      setNoteModalOpen(false);
      await loadAll();
      setActiveDoc(saved);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("保存记忆便签失败"));
    } finally {
      setSavingNote(false);
    }
  }

  function handleOpenHit(hit: NyxSearchHitView) {
    const metaKind = String(hit.metadata?.kind ?? "").toLowerCase();
    if (metaKind === "profile" || hit.rel_path.endsWith("profile.md")) {
      setSearchSubmitted("");
      setSearchQuery("");
      setFilter("all");
      return;
    }
    if (metaKind === "handoff" || hit.rel_path.endsWith("handoff.md")) {
      void openFullDoc("handoff");
      return;
    }
    if (metaKind === "project") {
      const slug =
        String(hit.metadata?.project_slug ?? "") ||
        hit.rel_path.replace(/^.*projects\//, "").replace(/\.md$/, "");
      if (slug) void openFullDoc("project", slug);
      return;
    }
    if (metaKind === "lesson" || /^lesson:/i.test(hit.doc_id) || hit.doc_id.startsWith("L-")) {
      const lessonId =
        hit.doc_id.replace(/^lesson:/i, "").trim() ||
        hit.rel_path.replace(/^.*lessons\//, "").replace(/\.md$/i, "");
      if (lessonId) void openFullDoc("lesson", lessonId);
    }
  }

  const verifyOk = status?.verify.ok ?? true;
  const issueCount = status?.verify.issue_count ?? 0;

  const showPinned = filter === "all" || filter === "pinned";
  const showProjects = filter === "all" || filter === "projects";
  const showLessons = filter === "all" || filter === "lessons";

  return (
    <div
      id="nyx-context-board"
      data-nyx-view="board"
      className="mx-auto flex w-full max-w-6xl flex-col gap-5 px-5 py-6 sm:px-8"
    >
      {/* ── Top Header ── */}
      <header className="flex flex-wrap items-start justify-between gap-4 border-b border-border/60 pb-4">
        <div className="flex flex-col gap-1.5">
          <div className="flex flex-wrap items-center gap-2.5">
            <h1 className="font-display text-2xl font-medium tracking-tight text-foreground">
              {t("Nyx 记忆与上下文")}
            </h1>
            <span
              id="nyx-verify-badge"
              data-ok={verifyOk ? "true" : "false"}
              className={cn(
                "inline-flex items-center gap-1.5 text-xs font-medium tabular-nums",
                verifyOk ? "text-muted-foreground" : "text-warning-foreground",
              )}
            >
              <StatusDot tone={verifyOk ? "ok" : "warn"} className="size-1.5" />
              <span>
                {verifyOk ? t("校验通过") : t("{count} 项问题", { count: issueCount })}
              </span>
            </span>
          </div>
          {status?.vault_root && (
            <div
              id="nyx-vault-root"
              className="inline-flex items-center gap-1.5 font-mono text-2xs text-muted-foreground"
              title={status.vault_root}
            >
              <FolderOpen className="size-3 shrink-0 text-muted-foreground" />
              <span className="truncate">{status.vault_root}</span>
            </div>
          )}
        </div>

        <Button
          type="button"
          id="nyx-new-note-btn"
          variant="default"
          size="sm"
          onClick={openCreateNoteModal}
        >
          <Plus className="size-3.5" />
          <span>{t("新建便签")}</span>
        </Button>
      </header>

      {/* ── Search & Filter Controls ── */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <form
          className="flex min-w-[240px] flex-1 items-center gap-2 sm:max-w-md"
          onSubmit={(e) => {
            e.preventDefault();
            void runSearch(searchQuery);
          }}
        >
          <div className="relative flex-1">
            <Search className="pointer-events-none absolute top-1/2 left-3 size-3.5 -translate-y-1/2 text-muted-foreground" />
            <input
              id="nyx-search-input"
              type="search"
              className="h-8 w-full rounded-md border border-border/80 bg-transparent pr-3 pl-9 text-xs text-foreground outline-none placeholder:text-muted-foreground focus:border-ring focus:ring-2 focus:ring-ring/20"
              placeholder={t("检索全部记忆便签与历史摘录（FTS5 + grep）…")}
              value={searchQuery}
              onChange={(e) => {
                const val = e.currentTarget.value;
                setSearchQuery(val);
                if (!val.trim()) {
                  setSearchSubmitted("");
                  setSearchHits([]);
                }
              }}
            />
          </div>
          <Button type="submit" id="nyx-search-submit" variant="outline" size="sm" disabled={searching}>
            {searching ? t("检索中…") : t("检索")}
          </Button>
        </form>

        <nav
          className="inline-flex flex-wrap items-center gap-1"
          role="tablist"
          aria-label={t("便签分类筛选")}
        >
          {(
            [
              ["all", t("全部"), 2 + projectDocs.length + lessonDocs.length],
              ["pinned", t("偏好与交接"), 2],
              ["projects", t("项目"), projectDocs.length],
              ["lessons", t("经验便签"), lessonDocs.length],
              ["history", t("覆写与整理"), overrides.length],
            ] as const
          ).map(([id, label, count]) => {
            const active = filter === id && !searchSubmitted;
            return (
              <button
                key={id}
                type="button"
                role="tab"
                aria-selected={active}
                data-nyx-tab={id}
                data-active={active ? "true" : "false"}
                className={cn(
                  "inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-md px-2.5 text-xs whitespace-nowrap transition-colors",
                  active
                    ? "bg-secondary text-foreground font-medium"
                    : "text-muted-foreground hover:bg-secondary/50 hover:text-foreground",
                )}
                onClick={() => {
                  setSearchSubmitted("");
                  setSearchQuery("");
                  setSearchHits([]);
                  setFilter(id);
                }}
              >
                <span>{label}</span>
                <span className="font-mono text-2xs text-muted-foreground tabular-nums">
                  {count}
                </span>
              </button>
            );
          })}
        </nav>
      </div>

      {error && (
        <div
          className="flex items-start gap-2 rounded-xl border border-error/30 bg-error-surface px-3.5 py-2.5 text-xs text-error-foreground"
          role="alert"
        >
          <AlertCircle className="mt-0.5 size-3.5 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {/* ── Search Results Mode ── */}
      {searchSubmitted ? (
        <section id="nyx-search-results" className="flex flex-col gap-3">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs text-muted-foreground">
              {t("关键词")} <strong className="text-foreground">“{searchSubmitted}”</strong> ·{" "}
              {t("命中 {count} 条记忆", { count: searchHits.length })}
            </span>
            <Button
              type="button"
              variant="ghost"
              size="xs"
              onClick={() => {
                setSearchQuery("");
                setSearchSubmitted("");
                setSearchHits([]);
              }}
            >
              {t("返回全部便签")}
            </Button>
          </div>
          {searchHits.length === 0 ? (
            <div className="rounded-lg border border-dashed border-border/80 bg-transparent p-10 text-center text-sm text-muted-foreground">
              {t("未找到匹配的记忆便签。")}
            </div>
          ) : (
            <div
              id="nyx-search-hits"
              className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3"
            >
              {searchHits.map((hit, idx) => (
                <button
                  key={`${hit.doc_id}-${idx}`}
                  type="button"
                  className="nyx-hit-card group flex cursor-pointer flex-col justify-between gap-3 rounded-lg border border-border/70 bg-card p-4 text-left transition-colors hover:border-border hover:bg-secondary/35"
                  onClick={() => handleOpenHit(hit)}
                >
                  <div className="flex flex-col gap-2">
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate text-sm font-medium text-foreground">
                        {hit.title}
                      </span>
                      {(hit.matched_modes ?? []).length > 0 && (
                        <span className="shrink-0 font-mono text-2xs text-muted-foreground">
                          {(hit.matched_modes ?? []).join(" · ")}
                        </span>
                      )}
                    </div>
                    <p className="line-clamp-4 text-xs leading-relaxed text-muted-foreground">
                      {hit.snippet}
                    </p>
                  </div>
                  <div className="truncate border-t border-border/50 pt-2 font-mono text-2xs text-muted-foreground">
                    {hit.rel_path}
                  </div>
                </button>
              ))}
            </div>
          )}
        </section>
      ) : filter === "history" ? (
        /* ── Dream & Overrides Audit View ── */
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-2" id="nyx-panel-history">
          <section className="flex flex-col gap-2 border-t border-border/60 pt-3">
            <header className="flex items-center justify-between gap-2 pb-1">
              <div className="flex items-center gap-2">
                <Sparkles className="size-3.5 text-muted-foreground" />
                <h2 className="text-sm font-medium text-foreground">{t("裁决覆写记录")}</h2>
              </div>
              <span className="font-mono text-xs text-muted-foreground tabular-nums">
                {overrides.length}
              </span>
            </header>
            {overrides.length === 0 ? (
              <p className="py-6 text-center text-xs text-muted-foreground">
                {t("暂无用户覆写记录。")}
              </p>
            ) : (
              <ul className="m-0 flex list-none flex-col divide-y divide-border/60 border-t border-border/60 p-0">
                {overrides.map((item) => (
                  <li
                    key={item.override_id}
                    className="flex flex-col gap-1 py-3 text-xs"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-2xs text-muted-foreground">
                        {item.escalation_id}
                      </span>
                      <span
                        className={cn(
                          "inline-flex items-center gap-1.5 text-2xs font-medium",
                          item.processed ? "text-muted-foreground" : "text-warning-foreground",
                        )}
                      >
                        <StatusDot tone={item.processed ? "ok" : "warn"} className="size-1.5" />
                        <span>{item.processed ? t("已整理") : t("待吸收")}</span>
                      </span>
                    </div>
                    <div className="font-medium text-foreground">{item.user_override}</div>
                    {item.reason && (
                      <div className="text-muted-foreground">{item.reason}</div>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className="flex flex-col gap-2 border-t border-border/60 pt-3">
            <header className="flex items-center justify-between gap-2 pb-1">
              <div className="flex items-center gap-2">
                <MoonStar className="size-3.5 text-muted-foreground" />
                <h2 className="text-sm font-medium text-foreground">{t("近期 Nyx Dream 整理")}</h2>
              </div>
              <span className="font-mono text-xs text-muted-foreground tabular-nums">
                {status?.recent_dreams.length ?? 0}
              </span>
            </header>
            {!status || status.recent_dreams.length === 0 ? (
              <p className="py-6 text-center text-xs text-muted-foreground">
                {t("尚未运行 Dream 离线整理。")}
              </p>
            ) : (
              <ul className="m-0 flex list-none flex-col divide-y divide-border/60 border-t border-border/60 p-0">
                {status.recent_dreams.map((dream) => (
                  <li
                    key={dream.dream_id}
                    className="flex flex-col gap-1 py-3 text-xs"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-2xs font-medium text-foreground">
                        {dream.dream_id}
                      </span>
                      <span className="font-mono text-2xs text-muted-foreground tabular-nums">
                        +{dream.lessons_created} / ~{dream.lessons_updated}
                      </span>
                    </div>
                    <p className="leading-relaxed text-muted-foreground">{dream.summary}</p>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </div>
      ) : loading && docs.length === 0 ? (
        <div className="rounded-lg border border-border/60 bg-transparent p-10 text-center text-sm text-muted-foreground">
          {t("正在展开 Nyx 记忆便签墙…")}
        </div>
      ) : (
        /* ── Neutral Memory Grid ── */
        <div
          id="nyx-sticky-grid"
          className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3"
        >
          {/* 1. Pinned Profile */}
          {showPinned && (
            <article
              data-note-kind="profile"
              className="flex flex-col justify-between gap-3 rounded-lg border border-border/70 bg-card p-4 transition-colors"
            >
              <div className="flex flex-col gap-2.5">
                <header className="flex items-center justify-between gap-2">
                  <div className="flex min-w-0 items-center gap-1.5 text-muted-foreground">
                    <Pin className="size-3.5 shrink-0" />
                    <span className="text-2xs font-medium tracking-wide">
                      {t("个人偏好 · 置顶")}
                    </span>
                  </div>
                  <div className="flex items-center gap-1">
                    {!editingProfile ? (
                      <Button
                        type="button"
                        id="nyx-profile-edit"
                        variant="ghost"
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

                <h2 className="font-display text-base font-medium text-foreground">
                  {t("我的跨项目偏好与协作习惯")}
                </h2>

                {profileSavedNotice && (
                  <div
                    className="flex items-center gap-1.5 text-2xs font-medium text-muted-foreground"
                    role="status"
                  >
                    <StatusDot tone="ok" className="size-1.5" />
                    <span>{t("已保存 profile.md")}</span>
                  </div>
                )}

                {editingProfile ? (
                  <textarea
                    id="nyx-profile-editor"
                    rows={8}
                    className="block w-full resize-y rounded-md border border-border bg-background p-3 font-mono text-xs leading-relaxed text-foreground outline-none focus:border-ring focus:ring-2 focus:ring-ring/20"
                    value={profileDraft}
                    onChange={(e) => setProfileDraft(e.currentTarget.value)}
                  />
                ) : profileDoc?.content ? (
                  <pre
                    id="nyx-profile-content"
                    className="m-0 max-h-56 overflow-auto whitespace-pre-wrap break-words rounded-md bg-muted/45 p-3 font-mono text-xs leading-relaxed text-foreground/90"
                  >
                    {profileDoc.content}
                  </pre>
                ) : (
                  <p className="rounded-md bg-muted/35 p-3 text-xs leading-relaxed text-muted-foreground">
                    {t("尚未创建 profile.md，点击右上角「编辑」记下你的工作习惯，Zeus 每次对话都会记住。")}
                  </p>
                )}
              </div>

              <footer className="flex items-center justify-between gap-2 border-t border-border/50 pt-2 font-mono text-2xs text-muted-foreground tabular-nums">
                <span className="truncate">context/profile.md</span>
                <span>{formatUpdatedDate(profileDoc?.doc.updated_at)}</span>
              </footer>
            </article>
          )}

          {/* 2. Handoff */}
          {showPinned && (
            <article
              data-note-kind="handoff"
              className="group flex cursor-pointer flex-col justify-between gap-3 rounded-lg border border-border/70 bg-card p-4 transition-colors hover:border-border hover:bg-secondary/30"
              onClick={() => void openFullDoc("handoff")}
            >
              <div className="flex flex-col gap-2.5">
                <header className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 text-muted-foreground">
                    <History className="size-3.5" />
                    <span className="text-2xs font-medium tracking-wide">
                      {t("阶段交接摘要")}
                    </span>
                  </div>
                  <span className="text-2xs text-muted-foreground">
                    {t("自动同步")}
                  </span>
                </header>

                <h2 className="font-display text-base font-medium text-foreground">
                  {t("当前连续上下文接力单")}
                </h2>

                {handoffDoc?.content ? (
                  <pre className="m-0 max-h-56 overflow-hidden whitespace-pre-wrap break-words rounded-md bg-muted/45 p-3 font-mono text-xs leading-relaxed text-foreground/85">
                    {handoffDoc.content}
                  </pre>
                ) : (
                  <p className="rounded-md bg-muted/35 p-3 text-xs leading-relaxed text-muted-foreground">
                    {t("尚无阶段交接摘要。当你在 Zeus 主流点击「阶段交接」时，接力上下文会自动沉淀于此。")}
                  </p>
                )}
              </div>

              <footer className="flex items-center justify-between gap-2 border-t border-border/50 pt-2 font-mono text-2xs text-muted-foreground tabular-nums">
                <span className="truncate">context/handoff.md</span>
                <span>{formatUpdatedDate(handoffDoc?.doc.updated_at)}</span>
              </footer>
            </article>
          )}

          {/* 3. Project Context Cards */}
          {showProjects &&
            projectDocs.map((doc) => (
              <article
                key={`project:${doc.slug}`}
                data-note-kind="project"
                data-project-doc={doc.slug}
                className="group flex cursor-pointer flex-col justify-between gap-3 rounded-lg border border-border/70 bg-card p-4 transition-colors hover:border-border hover:bg-secondary/30"
                onClick={() => void openFullDoc("project", doc.slug)}
              >
                <div className="flex flex-col gap-2">
                  <header className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 text-muted-foreground">
                      <FolderOpen className="size-3.5" />
                      <span className="text-2xs font-medium tracking-wide">
                        {t("项目记忆")}
                      </span>
                    </div>
                    <span className="font-mono text-2xs text-muted-foreground">
                      @{doc.slug}
                    </span>
                  </header>

                  <h2 className="font-display text-base font-medium text-foreground">
                    {doc.title || doc.slug}
                  </h2>

                  <p className="line-clamp-5 whitespace-pre-wrap text-xs leading-relaxed text-muted-foreground">
                    {doc.preview || t("点击查看或编辑该项目上下文文档…")}
                  </p>
                </div>

                <footer className="flex items-center justify-between gap-2 border-t border-border/50 pt-2 font-mono text-2xs text-muted-foreground tabular-nums">
                  <span className="truncate">{doc.rel_path}</span>
                  <span>{formatUpdatedDate(doc.updated_at)}</span>
                </footer>
              </article>
            ))}

          {/* 4. Lessons */}
          {showLessons &&
            lessonDocs.map((doc) => (
              <article
                key={`lesson:${doc.slug}`}
                data-note-kind="lesson"
                data-lesson-doc={doc.slug}
                className="group flex cursor-pointer flex-col justify-between gap-3 rounded-lg border border-border/70 bg-card p-4 transition-colors hover:border-border hover:bg-secondary/30"
                onClick={() => void openFullDoc("lesson", doc.slug)}
              >
                <div className="flex flex-col gap-2">
                  <header className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 text-muted-foreground">
                      <StickyNote className="size-3.5" />
                      <span className="text-2xs font-medium tracking-wide">
                        {t("经验便签")}
                      </span>
                    </div>
                    <span
                      className="inline-flex items-center gap-1.5 text-2xs font-medium text-muted-foreground"
                      data-retired={doc.status === "retired" ? "true" : "false"}
                    >
                      <StatusDot
                        tone={doc.status === "retired" ? "muted" : "ok"}
                        className="size-1.5"
                      />
                      <span>{doc.status === "retired" ? t("已退役") : t("活跃")}</span>
                    </span>
                  </header>

                  <h2 className="font-display text-base font-medium leading-snug text-foreground">
                    {doc.title}
                  </h2>

                  {doc.trigger && (
                    <div className="line-clamp-1 rounded-md bg-muted/45 px-2 py-1 text-2xs text-muted-foreground">
                      <span className="font-medium text-foreground/80">{t("场景")}：</span>
                      {doc.trigger}
                    </div>
                  )}

                  <p className="line-clamp-4 whitespace-pre-wrap text-xs leading-relaxed text-muted-foreground">
                    {doc.preview || doc.rule || t("点击展开完整便签内容…")}
                  </p>

                  {doc.tags && doc.tags.length > 0 && (
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 pt-0.5 font-mono text-2xs text-muted-foreground">
                      {doc.tags.slice(0, 4).map((tag) => (
                        <span key={tag} className="inline-flex items-center gap-0.5">
                          <Tag className="size-2.5 opacity-60" />
                          {tag}
                        </span>
                      ))}
                    </div>
                  )}
                </div>

                <footer className="flex items-center justify-between gap-2 border-t border-border/50 pt-2 font-mono text-2xs text-muted-foreground tabular-nums">
                  <span className="truncate">{doc.slug}</span>
                  <span>{formatUpdatedDate(doc.updated_at)}</span>
                </footer>
              </article>
            ))}

          {/* Quick Add Note CTA */}
          {(filter === "all" || filter === "lessons") && (
            <button
              type="button"
              className="flex min-h-[180px] cursor-pointer flex-col items-center justify-center gap-2 rounded-lg border border-dashed border-border/80 bg-transparent p-6 text-center text-muted-foreground transition-colors hover:border-border hover:bg-secondary/35 hover:text-foreground"
              onClick={openCreateNoteModal}
            >
              <Plus className="size-4 text-muted-foreground" />
              <span className="text-xs font-medium">{t("贴一张新的记忆便签")}</span>
              <span className="max-w-[200px] text-2xs text-muted-foreground">
                {t("记录坑点、架构约束或偏好规则，写入本地 Vault")}
              </span>
            </button>
          )}
        </div>
      )}

      {/* ── Focused Note Reader / Editor Modal ── */}
      {(activeDoc || loadingDoc) && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-[var(--backdrop-scrim)] p-4 backdrop-blur-[2px]"
          role="dialog"
          aria-modal="true"
          id="nyx-note-detail-modal"
          onClick={(e) => {
            if (e.target === e.currentTarget) setActiveDoc(null);
          }}
        >
          <div className="flex max-h-[85dvh] w-full max-w-2xl flex-col overflow-hidden rounded-xl border border-border bg-card shadow-popover">
            <header className="flex items-center justify-between gap-3 border-b border-border/70 px-5 py-3.5">
              <div className="flex min-w-0 items-center gap-2">
                {activeDoc?.doc.kind === "project" ? (
                  <FolderOpen className="size-4 shrink-0 text-muted-foreground" />
                ) : activeDoc?.doc.kind === "lesson" ? (
                  <BookOpen className="size-4 shrink-0 text-muted-foreground" />
                ) : (
                  <FileText className="size-4 shrink-0 text-muted-foreground" />
                )}
                <div className="min-w-0">
                  <h3 className="truncate font-display text-base font-medium text-foreground">
                    {activeDoc?.doc.title ?? t("加载中…")}
                  </h3>
                  {activeDoc && (
                    <div className="truncate font-mono text-2xs text-muted-foreground">
                      {activeDoc.doc.rel_path}
                    </div>
                  )}
                </div>
              </div>

              <div className="flex shrink-0 items-center gap-1.5">
                {activeDoc?.doc.kind === "lesson" && (
                  <Button
                    type="button"
                    id="nyx-edit-lesson-btn"
                    variant="outline"
                    size="xs"
                    onClick={() => openEditLessonModal(activeDoc)}
                  >
                    <Pencil className="size-3" />
                    <span>{t("编辑便签")}</span>
                  </Button>
                )}
                {activeDoc?.doc.kind === "project" && !editingActiveDoc && (
                  <Button
                    type="button"
                    id="nyx-edit-project-btn"
                    variant="outline"
                    size="xs"
                    onClick={() => {
                      setProjectDraft(activeDoc.content);
                      setEditingActiveDoc(true);
                    }}
                  >
                    <Pencil className="size-3" />
                    <span>{t("编辑")}</span>
                  </Button>
                )}
                {activeDoc?.doc.kind === "project" && editingActiveDoc && (
                  <>
                    <Button
                      type="button"
                      variant="ghost"
                      size="xs"
                      onClick={() => setEditingActiveDoc(false)}
                    >
                      {t("取消")}
                    </Button>
                    <Button
                      type="button"
                      id="nyx-save-project-btn"
                      variant="default"
                      size="xs"
                      disabled={savingDoc}
                      onClick={() => void handleSaveProjectDoc()}
                    >
                      {savingDoc ? t("保存中…") : t("保存")}
                    </Button>
                  </>
                )}
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-sm"
                  aria-label={t("关闭")}
                  onClick={() => setActiveDoc(null)}
                >
                  <X className="size-4" />
                </Button>
              </div>
            </header>

            <div className="flex-1 overflow-y-auto p-5">
              {loadingDoc || !activeDoc ? (
                <p className="text-xs text-muted-foreground">{t("正在读取便签内容…")}</p>
              ) : activeDoc.doc.kind === "project" && editingActiveDoc ? (
                <textarea
                  id="nyx-project-editor"
                  rows={14}
                  className="block w-full resize-y rounded-xl border border-border bg-background p-3.5 font-mono text-xs leading-relaxed text-foreground outline-none focus:border-ring focus:ring-2 focus:ring-ring/20"
                  value={projectDraft}
                  onChange={(e) => setProjectDraft(e.currentTarget.value)}
                />
              ) : (
                <pre
                  id={
                    activeDoc.doc.kind === "project"
                      ? "nyx-project-content"
                      : activeDoc.doc.kind === "lesson"
                        ? "nyx-lesson-content"
                        : "nyx-detail-content"
                  }
                  className="m-0 whitespace-pre-wrap break-words rounded-lg bg-muted/40 p-4 font-mono text-xs leading-relaxed text-foreground/90"
                >
                  {activeDoc.content || t("（空文档）")}
                </pre>
              )}
            </div>
          </div>
        </div>
      )}

      {/* ── Create / Edit Lesson Sticky-Note Modal ── */}
      {noteModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-[var(--backdrop-scrim)] p-4 backdrop-blur-[2px]"
          role="dialog"
          aria-modal="true"
          id="nyx-note-editor-modal"
          onClick={(e) => {
            if (e.target === e.currentTarget) setNoteModalOpen(false);
          }}
        >
          <form
            className="flex w-full max-w-lg flex-col overflow-hidden rounded-xl border border-border bg-card shadow-popover"
            onSubmit={(e) => void handleSubmitNote(e)}
          >
            <header className="flex items-center justify-between gap-2 border-b border-border/70 px-5 py-3.5">
              <div className="flex items-center gap-2">
                <StickyNote className="size-4 text-muted-foreground" />
                <h3 className="font-display text-base font-medium text-foreground">
                  {editingLessonId ? t("编辑记忆便签") : t("新建记忆便签")}
                </h3>
              </div>
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                aria-label={t("关闭")}
                onClick={() => setNoteModalOpen(false)}
              >
                <X className="size-4" />
              </Button>
            </header>

            <div className="flex flex-col gap-3.5 p-5">
              <div className="flex flex-col gap-1">
                <label htmlFor="nyx-note-title" className="text-xs font-medium text-foreground">
                  {t("便签标题")} *
                </label>
                <input
                  id="nyx-note-title"
                  type="text"
                  required
                  className="h-9 rounded-lg border border-border bg-background px-3 text-xs text-foreground outline-none focus:border-ring focus:ring-2 focus:ring-ring/20"
                  placeholder={t("例如：默认使用 Olympus 金色主题与 Editorial 混排")}
                  value={noteTitle}
                  onChange={(e) => setNoteTitle(e.currentTarget.value)}
                />
              </div>

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div className="flex flex-col gap-1">
                  <label htmlFor="nyx-note-trigger" className="text-xs font-medium text-foreground">
                    {t("触发场景（可选）")}
                  </label>
                  <input
                    id="nyx-note-trigger"
                    type="text"
                    className="h-9 rounded-lg border border-border bg-background px-3 text-xs text-foreground outline-none focus:border-ring focus:ring-2 focus:ring-ring/20"
                    placeholder={t("例如：前端外观重构或主题设计时")}
                    value={noteTrigger}
                    onChange={(e) => setNoteTrigger(e.currentTarget.value)}
                  />
                </div>
                <div className="flex flex-col gap-1">
                  <label htmlFor="nyx-note-tags" className="text-xs font-medium text-foreground">
                    {t("标签（逗号分隔）")}
                  </label>
                  <input
                    id="nyx-note-tags"
                    type="text"
                    className="h-9 rounded-lg border border-border bg-background px-3 font-mono text-xs text-foreground outline-none focus:border-ring focus:ring-2 focus:ring-ring/20"
                    placeholder="ui, theme, workflow"
                    value={noteTags}
                    onChange={(e) => setNoteTags(e.currentTarget.value)}
                  />
                </div>
              </div>

              <div className="flex flex-col gap-1">
                <label htmlFor="nyx-note-rule" className="text-xs font-medium text-foreground">
                  {t("核心规则 / 一句话结论（可选）")}
                </label>
                <input
                  id="nyx-note-rule"
                  type="text"
                  className="h-9 rounded-lg border border-border bg-background px-3 text-xs text-foreground outline-none focus:border-ring focus:ring-2 focus:ring-ring/20"
                  placeholder={t("留空将自动取正文首行或标题")}
                  value={noteRule}
                  onChange={(e) => setNoteRule(e.currentTarget.value)}
                />
              </div>

              <div className="flex flex-col gap-1">
                <label htmlFor="nyx-note-body" className="text-xs font-medium text-foreground">
                  {t("详细内容")}
                </label>
                <textarea
                  id="nyx-note-body"
                  rows={5}
                  className="rounded-lg border border-border bg-background p-3 font-mono text-xs leading-relaxed text-foreground outline-none focus:border-ring focus:ring-2 focus:ring-ring/20"
                  placeholder={t("写下想让 Zeus 长期记住的上下文、约束或经验细节…")}
                  value={noteBody}
                  onChange={(e) => setNoteBody(e.currentTarget.value)}
                />
              </div>
            </div>

            <footer className="flex items-center justify-end gap-2 border-t border-border bg-background/60 px-5 py-3">
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => setNoteModalOpen(false)}
              >
                {t("取消")}
              </Button>
              <Button
                type="submit"
                id="nyx-note-save-btn"
                variant="default"
                size="sm"
                disabled={savingNote || !noteTitle.trim()}
              >
                {savingNote ? t("保存中…") : t("保存便签")}
              </Button>
            </footer>
          </form>
        </div>
      )}
    </div>
  );
}

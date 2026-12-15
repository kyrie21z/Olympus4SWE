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
import type { NyxOpenRequest } from "./ZeusShell";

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
    const slug = docId.replace(/^project:/i, "").trim() ||
      hit.rel_path.replace(/^.*projects\//, "").replace(/\.md$/i, "");
    return slug ? { kind: "project", slug } : null;
  }
  if (rawKind === "lesson" || docId.startsWith("lesson:")) {
    const slug = docId.replace(/^lesson:/i, "").trim() ||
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

  const openProjectDoc = useCallback(async (slug: string) => {
    setSelectedProjectSlug(slug);
    setError(null);
    try {
      const doc = await getNyxDoc("project", slug);
      setSelectedProjectDoc(doc);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("读取 Nyx 文档失败"));
    }
  }, [t]);

  const openLessonDoc = useCallback(async (slug: string) => {
    setSelectedLessonSlug(slug);
    setError(null);
    try {
      const doc = await getNyxDoc("lesson", slug);
      setSelectedLessonDoc(doc);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("读取 Nyx 文档失败"));
    }
  }, [t]);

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

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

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

  if (!open) return null;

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
    <div className="nyx-drawer-backdrop" onClick={onClose}>
      <aside
        id="nyx-context-drawer"
        className="nyx-drawer"
        role="dialog"
        aria-modal="true"
        aria-label={t("Nyx 上下文 Vault")}
        onClick={(e) => e.stopPropagation()}
      >
        <header className="nyx-drawer-head">
          <div className="nyx-drawer-title-row">
            <h2 className="nyx-drawer-title">{t("Nyx 上下文 Vault")}</h2>
            <span
              id="nyx-verify-badge"
              className="nyx-verify-badge"
              data-ok={verifyOk ? "true" : "false"}
            >
              <span
                className="zeus-dot"
                data-tone={verifyOk ? "ok" : "warn"}
                aria-hidden="true"
              />
              <span>
                {verifyOk
                  ? t("校验通过")
                  : t("{count} 项问题", { count: issueCount })}
              </span>
            </span>
          </div>
          <button
            type="button"
            id="nyx-drawer-close"
            className="btn btn-quiet zeus-icon-btn"
            aria-label={t("关闭")}
            onClick={onClose}
          >
            ×
          </button>
        </header>

        {status?.vault_root && (
          <div className="nyx-vault-root" id="nyx-vault-root" title={status.vault_root}>
            {status.vault_root}
          </div>
        )}

        <nav className="nyx-tabs" role="tablist" aria-label={t("Nyx 上下文 Vault")}>
          {(
            [
              ["profile", t("Profile")],
              ["projects", t("项目")],
              ["lessons", t("Lessons")],
              ["search", t("检索 / Dream")],
            ] as const
          ).map(([id, label]) => (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={tab === id}
              className="nyx-tab"
              data-nyx-tab={id}
              data-active={tab === id ? "true" : "false"}
              onClick={() => setTab(id)}
            >
              {label}
            </button>
          ))}
        </nav>

        {error && (
          <div className="nyx-error" role="alert">
            {error}
          </div>
        )}

        <div className="nyx-drawer-body">
          {tab === "profile" && (
            <div className="nyx-panel" id="nyx-panel-profile">
              <section className="nyx-doc-card">
                <header className="nyx-doc-head">
                  <div className="nyx-doc-path-group">
                    <strong className="nyx-doc-path">context/profile.md</strong>
                    <span className="nyx-local-tag">{t("本地文件")}</span>
                  </div>
                  <div className="nyx-doc-actions">
                    {!editingProfile ? (
                      <button
                        type="button"
                        id="nyx-profile-edit"
                        className="btn btn-quiet"
                        onClick={() => {
                          setProfileDraft(profileDoc?.content ?? "");
                          setEditingProfile(true);
                          setProfileSavedNotice(false);
                        }}
                      >
                        {t("编辑")}
                      </button>
                    ) : (
                      <>
                        <button
                          type="button"
                          className="btn btn-quiet"
                          onClick={() => setEditingProfile(false)}
                        >
                          {t("取消")}
                        </button>
                        <button
                          type="button"
                          id="nyx-profile-save"
                          className="btn btn-primary"
                          disabled={savingProfile}
                          onClick={() => void handleSaveProfile()}
                        >
                          {savingProfile ? t("保存中…") : t("保存")}
                        </button>
                      </>
                    )}
                  </div>
                </header>

                {profileSavedNotice && (
                  <p className="nyx-saved-notice" role="status">
                    {t("已保存 profile.md")}
                  </p>
                )}

                {editingProfile ? (
                  <textarea
                    id="nyx-profile-editor"
                    className="nyx-editor"
                    rows={10}
                    value={profileDraft}
                    onChange={(e) => setProfileDraft(e.currentTarget.value)}
                  />
                ) : profileDoc?.content ? (
                  <pre className="nyx-doc-pre" id="nyx-profile-content">
                    {profileDoc.content}
                  </pre>
                ) : (
                  <p className="nyx-empty">
                    {t("尚未创建 profile.md，点击编辑可立即创建。")}
                  </p>
                )}
              </section>

              <section className="nyx-doc-card">
                <header className="nyx-doc-head">
                  <div className="nyx-doc-path-group">
                    <strong className="nyx-doc-path">context/handoff.md</strong>
                    <span className="nyx-local-tag">{t("最近交接摘要（只读）")}</span>
                  </div>
                </header>
                {handoffDoc?.content ? (
                  <pre className="nyx-doc-pre">{handoffDoc.content}</pre>
                ) : (
                  <p className="nyx-empty">{t("暂无 handoff.md")}</p>
                )}
              </section>
            </div>
          )}

          {tab === "projects" && (
            <div className="nyx-panel" id="nyx-panel-projects">
              {projectDocs.length === 0 ? (
                <p className="nyx-empty">{t("暂无项目上下文文档。")}</p>
              ) : (
                <>
                  <ul className="nyx-doc-list">
                    {projectDocs.map((doc) => (
                      <li key={doc.slug}>
                        <button
                          type="button"
                          className="nyx-doc-list-btn"
                          data-project-doc={doc.slug}
                          data-active={selectedProjectSlug === doc.slug ? "true" : "false"}
                          onClick={() => void openProjectDoc(doc.slug)}
                        >
                          <span>{doc.title || doc.slug}</span>
                          <span className="nyx-meta-mono">{doc.rel_path}</span>
                        </button>
                      </li>
                    ))}
                  </ul>
                  {selectedProjectDoc && (
                    <section className="nyx-doc-card">
                      <header className="nyx-doc-head">
                        <strong className="nyx-doc-path">
                          {selectedProjectDoc.doc.rel_path}
                        </strong>
                        <span className="nyx-local-tag">{t("本地文件")}</span>
                      </header>
                      <pre className="nyx-doc-pre" id="nyx-project-content">
                        {selectedProjectDoc.content}
                      </pre>
                    </section>
                  )}
                </>
              )}
            </div>
          )}

          {tab === "lessons" && (
            <div className="nyx-panel" id="nyx-panel-lessons">
              {lessonDocs.length === 0 ? (
                <p className="nyx-empty">{t("暂无 Lesson 记录。")}</p>
              ) : (
                <>
                  <ul className="nyx-doc-list">
                    {lessonDocs.map((doc) => {
                      const retired = doc.status === "retired";
                      return (
                        <li key={doc.slug}>
                          <button
                            type="button"
                            className="nyx-doc-list-btn"
                            data-lesson-doc={doc.slug}
                            data-active={selectedLessonSlug === doc.slug ? "true" : "false"}
                            onClick={() => void openLessonDoc(doc.slug)}
                          >
                            <span className="nyx-lesson-title">{doc.title || doc.slug}</span>
                            <span
                              className="nyx-status-tag"
                              data-retired={retired ? "true" : "false"}
                            >
                              {retired ? t("已退役") : t("活跃")}
                            </span>
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                  {selectedLessonDoc && (
                    <section className="nyx-doc-card">
                      <header className="nyx-doc-head">
                        <strong className="nyx-doc-path">
                          {selectedLessonDoc.doc.rel_path}
                        </strong>
                        <span
                          className="nyx-status-tag"
                          data-retired={
                            selectedLessonDoc.doc.status === "retired" ? "true" : "false"
                          }
                        >
                          {selectedLessonDoc.doc.status === "retired"
                            ? t("已退役")
                            : t("活跃")}
                        </span>
                      </header>
                      <pre className="nyx-doc-pre" id="nyx-lesson-content">
                        {selectedLessonDoc.content}
                      </pre>
                    </section>
                  )}
                </>
              )}
            </div>
          )}

          {tab === "search" && (
            <div className="nyx-panel" id="nyx-panel-search">
              <form
                className="nyx-search-form"
                onSubmit={(e) => {
                  e.preventDefault();
                  void runSearch(searchQuery);
                }}
              >
                <div className="nyx-search-row">
                  <input
                    type="search"
                    id="nyx-search-input"
                    className="nyx-search-input"
                    value={searchQuery}
                    placeholder={t("三路混合检索（FTS5 + grep + vector）…")}
                    onChange={(e) => setSearchQuery(e.currentTarget.value)}
                  />
                  <button
                    type="submit"
                    id="nyx-search-submit"
                    className="btn btn-primary"
                    disabled={searching}
                  >
                    {t("检索")}
                  </button>
                </div>

                <div className="nyx-search-sources">
                  <span>{t("检索范围：")}</span>
                  <label className="nyx-check">
                    <input
                      type="checkbox"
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
                  <label className="nyx-check">
                    <input
                      type="checkbox"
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
                <section className="nyx-hits-section">
                  {searchHits.length === 0 ? (
                    <p className="nyx-empty">{t("无匹配结果")}</p>
                  ) : (
                    <ul className="nyx-hits-list" id="nyx-search-hits">
                      {searchHits.map((hit) => {
                        const clickable = Boolean(resolveHitTarget(hit));
                        return (
                          <li key={`${hit.source}:${hit.doc_id}:${hit.rel_path}`}>
                            <button
                              type="button"
                              className="nyx-hit-card"
                              disabled={!clickable}
                              onClick={() => handleOpenSearchHit(hit)}
                            >
                              <div className="nyx-hit-head">
                                <strong>{hit.title || hit.doc_id}</strong>
                                <span className="nyx-meta-mono">
                                  {(hit.matched_modes || []).join(" + ") || hit.source}
                                </span>
                              </div>
                              <div className="nyx-hit-path">{hit.rel_path}</div>
                              {hit.snippet && <p className="nyx-hit-snippet">{hit.snippet}</p>}
                            </button>
                          </li>
                        );
                      })}
                    </ul>
                  )}
                </section>
              )}

              <section className="nyx-section">
                <h3 className="nyx-section-title">{t("Dream 巩固报告")}</h3>
                {(status?.recent_dreams ?? []).length === 0 ? (
                  <p className="nyx-empty">{t("暂无 Dream 巩固报告。")}</p>
                ) : (
                  <ul className="nyx-dream-list">
                    {(status?.recent_dreams ?? []).map((dream) => (
                      <li key={dream.dream_id} className="nyx-doc-card nyx-dream-card">
                        <div className="nyx-hit-head">
                          <strong>{dream.dream_id}</strong>
                          <span className="nyx-status-tag">{dream.status}</span>
                        </div>
                        <p className="nyx-hit-snippet">{dream.summary}</p>
                        <div className="nyx-meta-mono">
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

              <section className="nyx-section">
                <h3 className="nyx-section-title">{t("裁决覆盖审计（overrides.jsonl）")}</h3>
                {overrides.length === 0 ? (
                  <p className="nyx-empty">{t("暂无裁决覆盖记录。")}</p>
                ) : (
                  <ul className="nyx-override-list">
                    {overrides.map((entry) => (
                      <li key={entry.override_id} className="nyx-doc-card nyx-override-card">
                        <div className="nyx-hit-head">
                          <strong>{entry.escalation_id}</strong>
                          <span
                            className="nyx-status-tag"
                            data-processed={entry.processed ? "true" : "false"}
                          >
                            {entry.processed ? t("已巩固") : t("待巩固")}
                          </span>
                        </div>
                        <p className="nyx-hit-snippet">
                          {entry.original_ruling} → {entry.user_override}
                        </p>
                        {entry.reason && <div className="nyx-hit-path">{entry.reason}</div>}
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            </div>
          )}
        </div>

        {onBackToZeus && (
          <footer className="nyx-drawer-foot">
            <button
              type="button"
              className="btn btn-primary nyx-back-zeus-btn"
              onClick={() => {
                onClose();
                onBackToZeus();
              }}
            >
              {t("回到 Zeus")}
            </button>
          </footer>
        )}
      </aside>
    </div>
  );
}

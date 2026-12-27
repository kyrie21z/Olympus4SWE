/*
 * Left-sidebar Projects section with T3-style hover/context actions,
 * inline rename (IME-safe), active-run archive guard, and collapsible archived group.
 */
import {
  AlertTriangle,
  Archive,
  ArchiveRestore,
  ArrowUpRight,
  Check,
  ChevronDown,
  ChevronRight,
  FolderGit2,
  MoreHorizontal,
  PanelRightOpen,
  Pencil,
  Search,
  X,
} from "lucide-react";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent as ReactMouseEvent,
} from "react";
import { createPortal } from "react-dom";

import { ApiError } from "../api/client";
import {
  archiveZeusProject,
  renameZeusProject,
  unarchiveZeusProject,
  type ZeusProjectView,
} from "../api/zeusClient";
import { useT } from "../i18n";
import { cn } from "../lib/cn";
import { filterSidebarProjects, isImeComposingEvent } from "../lib/commandPalette";
import { Separator } from "./ui/separator";
import { StatusDot } from "./ui/status-dot";

type MenuAnchor =
  | { mode: "trigger" }
  | { mode: "point"; x: number; y: number };

type ProjectRowInteraction =
  | { kind: "idle" }
  | { kind: "menu"; slug: string; anchor: MenuAnchor }
  | { kind: "renaming"; slug: string; draft: string; submitting: boolean; error: string | null }
  | { kind: "confirm_archive"; slug: string; reason: string; submitting: boolean; error: string | null };

export interface ProjectSidebarSectionProps {
  projects: ZeusProjectView[];
  onMentionProject: (slug: string) => void;
  onOpenProjectRail: (slug: string) => void;
  onOpenProjectRuns: (slug: string) => void;
  onProjectUpdated: (project: ZeusProjectView) => void;
  onInteractionActiveChange?: (active: boolean) => void;
}

function projectTone(project: ZeusProjectView): "warn" | "ok" | "muted" {
  if (project.is_archived) return "muted";
  if (project.pending_escalation_count > 0) return "warn";
  if ((project.active_run_count ?? 0) > 0 || project.active_delegation_count > 0) return "ok";
  return "muted";
}

function rootBasename(rootPath: string): string {
  const normalized = rootPath.replace(/[/\\]+$/, "");
  const parts = normalized.split(/[/\\]/);
  return parts[parts.length - 1] || normalized;
}

const MENU_ESTIMATED_WIDTH = 204;
const MENU_ESTIMATED_HEIGHT = 188;
const VIEWPORT_PADDING = 8;

export function ProjectSidebarSection({
  projects,
  onMentionProject,
  onOpenProjectRail,
  onOpenProjectRuns,
  onProjectUpdated,
  onInteractionActiveChange,
}: ProjectSidebarSectionProps) {
  const t = useT();
  const [interaction, setInteraction] = useState<ProjectRowInteraction>({ kind: "idle" });
  const [archivedOpen, setArchivedOpen] = useState(false);
  const [archivedFilterOverride, setArchivedFilterOverride] = useState<boolean | null>(null);
  const [projectQuery, setProjectQuery] = useState("");
  const [filterFocused, setFilterFocused] = useState(false);
  const [busySlug, setBusySlug] = useState<string | null>(null);
  const [rowError, setRowError] = useState<{ slug: string; message: string } | null>(null);
  const [menuPos, setMenuPos] = useState<{ left: number; top: number } | null>(null);

  const menuRef = useRef<HTMLDivElement | null>(null);
  const renameInputRef = useRef<HTMLInputElement | null>(null);
  const filterInputRef = useRef<HTMLInputElement | null>(null);
  const triggerRefs = useRef<Record<string, HTMLButtonElement | null>>({});
  const rowRefs = useRef<Record<string, HTMLElement | null>>({});
  const composingRef = useRef(false);
  const filterComposingRef = useRef(false);

  const filteredProjects = useMemo(
    () => filterSidebarProjects(projects, projectQuery),
    [projects, projectQuery],
  );
  const activeProjects = filteredProjects.active;
  const archivedProjects = filteredProjects.archived;
  const totalActiveCount = useMemo(
    () => projects.reduce((count, project) => count + (project.is_archived ? 0 : 1), 0),
    [projects],
  );
  const showArchivedList = filteredProjects.hasQuery
    ? (archivedFilterOverride ?? archivedProjects.length > 0)
    : archivedOpen;

  useEffect(() => {
    setArchivedFilterOverride(null);
  }, [projectQuery]);

  useEffect(() => {
    if (interaction.kind === "idle") return;
    if ("submitting" in interaction && interaction.submitting) return;
    const isVisible =
      activeProjects.some((p) => p.slug === interaction.slug) ||
      (showArchivedList && archivedProjects.some((p) => p.slug === interaction.slug));
    if (!isVisible) {
      setInteraction({ kind: "idle" });
      setMenuPos(null);
    }
  }, [activeProjects, archivedProjects, interaction, showArchivedList]);

  const projectBySlug = useMemo(() => {
    const map = new Map<string, ZeusProjectView>();
    for (const project of projects) {
      map.set(project.slug, project);
    }
    return map;
  }, [projects]);

  const menuProject =
    interaction.kind === "menu" ? (projectBySlug.get(interaction.slug) ?? null) : null;

  useEffect(() => {
    onInteractionActiveChange?.(
      interaction.kind !== "idle" || busySlug !== null || filterFocused,
    );
  }, [interaction.kind, busySlug, filterFocused, onInteractionActiveChange]);

  useEffect(() => {
    return () => {
      onInteractionActiveChange?.(false);
    };
  }, [onInteractionActiveChange]);

  const closeInteraction = useCallback((restoreFocusSlug?: string) => {
    setInteraction({ kind: "idle" });
    setMenuPos(null);
    if (restoreFocusSlug) {
      window.requestAnimationFrame(() => {
        const target = triggerRefs.current[restoreFocusSlug] ?? rowRefs.current[restoreFocusSlug];
        target?.focus();
      });
    }
  }, []);

  // Position portal menu relative to pointer or trigger button, clamped inside viewport.
  useLayoutEffect(() => {
    if (interaction.kind !== "menu") {
      setMenuPos(null);
      return;
    }
    const menuEl = menuRef.current;
    const width = menuEl?.offsetWidth || MENU_ESTIMATED_WIDTH;
    const height = menuEl?.offsetHeight || MENU_ESTIMATED_HEIGHT;
    const vw = window.innerWidth;
    const vh = window.innerHeight;

    let rawLeft: number;
    let rawTop: number;
    if (interaction.anchor.mode === "point") {
      rawLeft = interaction.anchor.x;
      rawTop = interaction.anchor.y;
    } else {
      const triggerEl = triggerRefs.current[interaction.slug] ?? rowRefs.current[interaction.slug];
      const rect = triggerEl?.getBoundingClientRect();
      if (rect) {
        const rightCandidate = rect.right + 6;
        if (rightCandidate + width <= vw - VIEWPORT_PADDING) {
          rawLeft = rightCandidate;
          rawTop = rect.top;
        } else {
          rawLeft = rect.right - width;
          if (rawLeft < VIEWPORT_PADDING) rawLeft = rect.left;
          rawTop = rect.bottom + 4;
          if (rawTop + height > vh - VIEWPORT_PADDING) {
            rawTop = rect.top - height - 4;
          }
        }
      } else {
        rawLeft = VIEWPORT_PADDING;
        rawTop = VIEWPORT_PADDING;
      }
    }

    const left = Math.max(
      VIEWPORT_PADDING,
      Math.min(rawLeft, vw - width - VIEWPORT_PADDING),
    );
    const top = Math.max(
      VIEWPORT_PADDING,
      Math.min(rawTop, vh - height - VIEWPORT_PADDING),
    );
    setMenuPos({ left, top });
  }, [interaction]);

  // Focus first menuitem when menu opens.
  useEffect(() => {
    if (interaction.kind !== "menu") return;
    const frame = window.requestAnimationFrame(() => {
      const firstItem = menuRef.current?.querySelector<HTMLButtonElement>('[role="menuitem"]');
      firstItem?.focus();
    });
    return () => window.cancelAnimationFrame(frame);
  }, [interaction]);

  // Dismiss menu on outside pointerdown, Escape, or viewport resize.
  useEffect(() => {
    if (interaction.kind !== "menu") return;
    const activeSlug = interaction.slug;

    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (target && menuRef.current?.contains(target)) return;
      const triggerEl = triggerRefs.current[activeSlug];
      if (target && triggerEl?.contains(target)) return;
      closeInteraction();
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        closeInteraction(activeSlug);
      }
    };
    const handleResize = () => closeInteraction();

    document.addEventListener("pointerdown", handlePointerDown, true);
    document.addEventListener("keydown", handleKeyDown, true);
    window.addEventListener("resize", handleResize);
    return () => {
      document.removeEventListener("pointerdown", handlePointerDown, true);
      document.removeEventListener("keydown", handleKeyDown, true);
      window.removeEventListener("resize", handleResize);
    };
  }, [interaction, closeInteraction]);

  // Focus & select inline rename input immediately after commit when entering rename mode.
  useEffect(() => {
    if (interaction.kind !== "renaming") return;
    const input = renameInputRef.current;
    if (input) {
      input.focus();
      input.select();
    }
  }, [interaction.kind, interaction.kind === "renaming" ? interaction.slug : ""]);

  const describeActiveWork = useCallback(
    (project: ZeusProjectView): string => {
      const runs = project.active_run_count ?? 0;
      const dels = project.active_delegation_count ?? 0;
      if (runs > 0 && dels > 0) {
        return t("该项目有 {runs} 个运行中任务和 {delegations} 个活跃委派。归档仅隐藏项目，不会删除本地文件。", {
          runs,
          delegations: dels,
        });
      }
      if (runs > 0) {
        return t("该项目有 {runs} 个运行中任务。归档仅隐藏项目，不会删除本地文件。", { runs });
      }
      if (dels > 0) {
        return t("该项目有 {delegations} 个活跃委派。归档仅隐藏项目，不会删除本地文件。", {
          delegations: dels,
        });
      }
      return t("该项目仍有活跃任务。归档仅隐藏项目，不会删除本地文件。");
    },
    [t],
  );

  const openMenuAtTrigger = useCallback((slug: string) => {
    setRowError(null);
    setInteraction((prev) =>
      prev.kind === "menu" && prev.slug === slug
        ? { kind: "idle" }
        : { kind: "menu", slug, anchor: { mode: "trigger" } },
    );
  }, []);

  const openMenuAtPoint = useCallback((slug: string, x: number, y: number) => {
    setRowError(null);
    setInteraction({ kind: "menu", slug, anchor: { mode: "point", x, y } });
  }, []);

  const beginRename = useCallback((project: ZeusProjectView) => {
    setRowError(null);
    composingRef.current = false;
    setInteraction({
      kind: "renaming",
      slug: project.slug,
      draft: project.name,
      submitting: false,
      error: null,
    });
  }, []);

  const commitRename = useCallback(async () => {
    if (interaction.kind !== "renaming" || interaction.submitting) return;
    const { slug, draft } = interaction;
    const project = projectBySlug.get(slug);
    const cleaned = draft.trim();
    if (!cleaned) {
      setInteraction({
        kind: "renaming",
        slug,
        draft,
        submitting: false,
        error: t("项目名称不能为空"),
      });
      return;
    }
    if (project && cleaned === project.name) {
      closeInteraction(slug);
      return;
    }

    setInteraction({
      kind: "renaming",
      slug,
      draft,
      submitting: true,
      error: null,
    });
    try {
      const response = await renameZeusProject(slug, cleaned);
      onProjectUpdated(response.project);
      closeInteraction(slug);
    } catch (err) {
      setInteraction({
        kind: "renaming",
        slug,
        draft,
        submitting: false,
        error: err instanceof Error ? err.message : t("重命名项目失败"),
      });
    }
  }, [interaction, projectBySlug, t, onProjectUpdated, closeInteraction]);

  const executeArchive = useCallback(
    async (project: ZeusProjectView, force: boolean) => {
      setRowError(null);
      if (force) {
        setInteraction((prev) =>
          prev.kind === "confirm_archive" && prev.slug === project.slug
            ? { ...prev, submitting: true, error: null }
            : prev,
        );
      } else {
        setBusySlug(project.slug);
      }
      try {
        const response = await archiveZeusProject(project.slug, { force });
        onProjectUpdated(response.project);
        setInteraction({ kind: "idle" });
      } catch (err) {
        if (!force && err instanceof ApiError && err.status === 409) {
          setInteraction({
            kind: "confirm_archive",
            slug: project.slug,
            reason: describeActiveWork(project),
            submitting: false,
            error: null,
          });
          return;
        }
        const message = err instanceof Error ? err.message : t("归档项目失败");
        if (force) {
          setInteraction((prev) =>
            prev.kind === "confirm_archive" && prev.slug === project.slug
              ? { ...prev, submitting: false, error: message }
              : prev,
          );
        } else {
          setRowError({ slug: project.slug, message });
        }
      } finally {
        setBusySlug(null);
      }
    },
    [describeActiveWork, onProjectUpdated, t],
  );

  const requestArchive = useCallback(
    (project: ZeusProjectView) => {
      setRowError(null);
      const hasActiveWork =
        (project.active_run_count ?? 0) > 0 || project.active_delegation_count > 0;
      if (hasActiveWork) {
        setInteraction({
          kind: "confirm_archive",
          slug: project.slug,
          reason: describeActiveWork(project),
          submitting: false,
          error: null,
        });
        return;
      }
      setInteraction({ kind: "idle" });
      void executeArchive(project, false);
    },
    [describeActiveWork, executeArchive],
  );

  const executeUnarchive = useCallback(
    async (project: ZeusProjectView) => {
      setRowError(null);
      setInteraction({ kind: "idle" });
      setBusySlug(project.slug);
      try {
        const response = await unarchiveZeusProject(project.slug);
        onProjectUpdated(response.project);
      } catch (err) {
        setRowError({
          slug: project.slug,
          message: err instanceof Error ? err.message : t("恢复项目失败"),
        });
      } finally {
        setBusySlug(null);
      }
    },
    [onProjectUpdated, t],
  );

  const handleRowContextMenu = useCallback(
    (event: ReactMouseEvent<HTMLElement>, slug: string) => {
      if (interaction.kind === "renaming" && interaction.slug === slug) return;
      event.preventDefault();
      event.stopPropagation();
      openMenuAtPoint(slug, event.clientX, event.clientY);
    },
    [interaction, openMenuAtPoint],
  );

  const handleRowKeyDown = useCallback(
    (event: ReactKeyboardEvent<HTMLElement>, slug: string) => {
      if (interaction.kind === "renaming" && interaction.slug === slug) return;
      if ((event.shiftKey && event.key === "F10") || event.key === "ContextMenu") {
        event.preventDefault();
        event.stopPropagation();
        openMenuAtTrigger(slug);
      }
    },
    [interaction, openMenuAtTrigger],
  );

  const handleMenuKeyDown = useCallback(
    (event: ReactKeyboardEvent<HTMLDivElement>) => {
      const container = menuRef.current;
      if (!container) return;
      const items = Array.from(
        container.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not(:disabled)'),
      );
      if (items.length === 0) return;
      const currentIdx = items.indexOf(document.activeElement as HTMLButtonElement);
      if (event.key === "ArrowDown") {
        event.preventDefault();
        items[(currentIdx + 1) % items.length]?.focus();
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        items[(currentIdx - 1 + items.length) % items.length]?.focus();
      } else if (event.key === "Home") {
        event.preventDefault();
        items[0]?.focus();
      } else if (event.key === "End") {
        event.preventDefault();
        items[items.length - 1]?.focus();
      } else if (event.key === "Escape") {
        event.preventDefault();
        if (interaction.kind === "menu") closeInteraction(interaction.slug);
      }
    },
    [interaction, closeInteraction],
  );

  const renderProjectRow = (proj: ZeusProjectView, archived: boolean) => {
    const isMenuOpen = interaction.kind === "menu" && interaction.slug === proj.slug;
    const isRenaming = interaction.kind === "renaming" && interaction.slug === proj.slug;
    const isConfirmingArchive =
      interaction.kind === "confirm_archive" && interaction.slug === proj.slug;
    const isBusy = busySlug === proj.slug;
    const inlineRowError = rowError?.slug === proj.slug ? rowError.message : null;

    if (isRenaming) {
      return (
        <li key={proj.project_id} className="flex flex-col gap-1 rounded-lg px-1.5 py-1">
          <div className="flex w-full items-center gap-1">
            <input
              ref={renameInputRef}
              type="text"
              data-project-rename-input={proj.slug}
              aria-label={t("重命名项目")}
              disabled={interaction.submitting}
              className="h-7 min-w-0 flex-1 rounded-md border border-ring bg-card px-2 text-xs text-foreground outline-none disabled:opacity-60"
              value={interaction.draft}
              onChange={(e) => {
                const nextValue = e.currentTarget.value;
                setInteraction((prev) =>
                  prev.kind === "renaming" && prev.slug === proj.slug
                    ? { ...prev, draft: nextValue, error: null }
                    : prev,
                );
              }}
              onCompositionStart={() => {
                composingRef.current = true;
              }}
              onCompositionEnd={() => {
                composingRef.current = false;
              }}
              onKeyDown={(e) => {
                if (e.nativeEvent.isComposing || composingRef.current || e.keyCode === 229) {
                  return;
                }
                if (e.key === "Enter") {
                  e.preventDefault();
                  void commitRename();
                } else if (e.key === "Escape") {
                  e.preventDefault();
                  closeInteraction(proj.slug);
                }
              }}
            />
            <button
              type="button"
              data-project-rename-save={proj.slug}
              disabled={interaction.submitting}
              className="inline-flex size-6 shrink-0 cursor-pointer items-center justify-center rounded-md bg-primary text-primary-foreground transition-opacity hover:opacity-90 disabled:opacity-50"
              title={t("保存")}
              aria-label={t("保存")}
              onClick={() => void commitRename()}
            >
              <Check className="size-3" />
            </button>
            <button
              type="button"
              data-project-rename-cancel={proj.slug}
              disabled={interaction.submitting}
              className="inline-flex size-6 shrink-0 cursor-pointer items-center justify-center rounded-md text-sidebar-muted-foreground transition-colors hover:bg-sidebar-row-selected hover:text-sidebar-foreground disabled:opacity-50"
              title={t("取消")}
              aria-label={t("取消")}
              onClick={() => closeInteraction(proj.slug)}
            >
              <X className="size-3" />
            </button>
          </div>
          {interaction.error && (
            <p role="alert" className="px-1 text-3xs text-error">
              {interaction.error}
            </p>
          )}
        </li>
      );
    }

    if (isConfirmingArchive) {
      return (
        <li
          key={proj.project_id}
          data-project-archive-confirm={proj.slug}
          className="flex flex-col gap-2 rounded-lg border border-warning/40 bg-warning-surface/70 p-2 text-xs text-warning-foreground"
          onKeyDown={(e) => {
            if (e.key === "Escape") {
              e.preventDefault();
              closeInteraction(proj.slug);
            }
          }}
        >
          <div className="flex items-start gap-1.5">
            <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-warning" />
            <div className="min-w-0 flex-1">
              <div className="truncate font-medium text-sidebar-foreground">{proj.name}</div>
              <p className="mt-0.5 text-3xs leading-snug text-warning-foreground/90">
                {interaction.reason}
              </p>
            </div>
          </div>
          {interaction.error && (
            <p role="alert" className="text-3xs text-error">
              {interaction.error}
            </p>
          )}
          <div className="flex items-center justify-end gap-1.5">
            <button
              type="button"
              disabled={interaction.submitting}
              className="cursor-pointer rounded-md px-2 py-1 text-3xs font-medium text-sidebar-foreground transition-colors hover:bg-sidebar-row-selected disabled:opacity-50"
              onClick={() => closeInteraction(proj.slug)}
            >
              {t("取消")}
            </button>
            <button
              type="button"
              data-project-archive-force={proj.slug}
              disabled={interaction.submitting}
              className="cursor-pointer rounded-md bg-warning px-2 py-1 text-3xs font-medium text-primary-foreground transition-opacity hover:opacity-90 disabled:opacity-50"
              onClick={() => void executeArchive(proj, true)}
            >
              {interaction.submitting ? t("归档中…") : t("仍要归档")}
            </button>
          </div>
        </li>
      );
    }

    return (
      <li
        key={proj.project_id}
        data-project-row={proj.slug}
        data-archived={archived ? "true" : "false"}
        data-menu-open={isMenuOpen ? "true" : "false"}
        className="flex flex-col"
        onContextMenu={(e) => handleRowContextMenu(e, proj.slug)}
        onKeyDown={(e) => handleRowKeyDown(e, proj.slug)}
      >
        <div
          className={cn(
            "group flex items-center gap-0.5 rounded-lg transition-colors",
            isMenuOpen ? "bg-sidebar-row-selected" : "hover:bg-sidebar-row-hover",
            archived && "opacity-75 hover:opacity-100",
            isBusy && "pointer-events-none opacity-55",
          )}
        >
          <button
            ref={(el) => {
              rowRefs.current[proj.slug] = el;
            }}
            type="button"
            data-project-slug={proj.slug}
            className="flex min-w-0 flex-1 cursor-pointer items-center gap-2 py-1.5 pr-1 pl-2.5 text-left text-xs text-sidebar-foreground"
            onClick={() => {
              if (archived) {
                onOpenProjectRuns(proj.slug);
              } else {
                onMentionProject(proj.slug);
              }
            }}
            title={`@${proj.slug}`}
          >
            <StatusDot tone={projectTone(proj)} />
            <FolderGit2
              className={cn(
                "size-3.5 shrink-0",
                archived ? "text-sidebar-muted-foreground" : "text-primary/80",
              )}
            />
            <span className="truncate font-medium">{proj.name}</span>
            {!archived && (proj.message_count ?? 0) > 0 && (
              <span className="ml-auto shrink-0 font-mono text-3xs text-sidebar-muted-foreground">
                {Math.ceil((proj.message_count ?? 0) / 2)}
              </span>
            )}
          </button>

          {archived ? (
            <button
              type="button"
              data-unarchive-project={proj.slug}
              className="inline-flex size-6 shrink-0 cursor-pointer items-center justify-center rounded-md text-sidebar-muted-foreground opacity-70 transition-opacity hover:bg-sidebar-row-selected hover:text-primary group-hover:opacity-100 focus-visible:opacity-100"
              title={t("恢复项目")}
              aria-label={`${proj.name} ${t("恢复项目")}`}
              onClick={() => void executeUnarchive(proj)}
            >
              <ArchiveRestore className="size-3.5" />
            </button>
          ) : (
            <>
              <button
                type="button"
                data-open-project-rail={proj.slug}
                className="inline-flex size-5.5 shrink-0 cursor-pointer items-center justify-center rounded-md text-sidebar-muted-foreground opacity-60 transition-opacity hover:bg-sidebar-row-selected hover:text-sidebar-foreground group-hover:opacity-100 focus-visible:opacity-100"
                title={t("打开同项目历史问答")}
                aria-label={`${proj.name} ${t("打开同项目历史问答")}`}
                onClick={() => onOpenProjectRail(proj.slug)}
              >
                <PanelRightOpen className="size-3.5" />
              </button>
              <button
                type="button"
                className="inline-flex size-5.5 shrink-0 cursor-pointer items-center justify-center rounded-md text-sidebar-muted-foreground opacity-60 transition-opacity hover:bg-sidebar-row-selected hover:text-sidebar-foreground group-hover:opacity-100 focus-visible:opacity-100"
                title={t("查看项目运行")}
                aria-label={`${proj.name} ${t("查看项目运行")}`}
                onClick={() => onOpenProjectRuns(proj.slug)}
              >
                <ArrowUpRight className="size-3.5" />
              </button>
            </>
          )}

          <button
            ref={(el) => {
              triggerRefs.current[proj.slug] = el;
            }}
            type="button"
            data-project-menu-trigger={proj.slug}
            data-open={isMenuOpen ? "true" : "false"}
            aria-haspopup="menu"
            aria-expanded={isMenuOpen}
            title={t("项目操作")}
            aria-label={`${proj.name} ${t("项目操作")}`}
            className={cn(
              "mr-1 inline-flex size-5.5 shrink-0 cursor-pointer items-center justify-center rounded-md text-sidebar-muted-foreground transition-opacity hover:bg-sidebar-row-selected hover:text-sidebar-foreground focus-visible:opacity-100",
              isMenuOpen ? "opacity-100 text-sidebar-foreground" : "opacity-0 group-hover:opacity-100 group-focus-within:opacity-100",
            )}
            onClick={(e) => {
              e.stopPropagation();
              openMenuAtTrigger(proj.slug);
            }}
          >
            <MoreHorizontal className="size-3.5" />
          </button>
        </div>

        {inlineRowError && (
          <p role="alert" className="px-2.5 pt-0.5 text-3xs text-error">
            {inlineRowError}
          </p>
        )}
      </li>
    );
  };

  return (
    <section className="flex flex-col gap-1" id="zeus-projects-section">
      <div className="flex items-center justify-between gap-1.5 px-2.5 text-3xs font-semibold uppercase tracking-wider text-sidebar-muted-foreground">
        <span>{t("项目")}</span>
        {projects.length > 0 && (
          <span className="font-mono text-3xs font-normal opacity-75">
            {filteredProjects.hasQuery
              ? `${filteredProjects.totalMatched}/${projects.length}`
              : totalActiveCount}
          </span>
        )}
      </div>

      {projects.length > 0 && (
        <div className="px-1.5 pb-0.5">
          <div className="flex h-7 items-center gap-1.5 rounded-lg border border-sidebar-border/80 bg-sidebar-row-hover/55 px-2 text-xs text-sidebar-foreground transition-colors focus-within:border-ring focus-within:bg-card">
            <Search
              className="size-3 shrink-0 text-sidebar-muted-foreground"
              aria-hidden="true"
            />
            <input
              ref={filterInputRef}
              id="zeus-project-filter-input"
              type="text"
              value={projectQuery}
              aria-label={t("过滤项目")}
              placeholder={t("过滤项目名或 slug…")}
              autoComplete="off"
              spellCheck={false}
              className="min-w-0 flex-1 bg-transparent text-xs text-sidebar-foreground placeholder:text-sidebar-muted-foreground/75 outline-none"
              onChange={(e) => setProjectQuery(e.currentTarget.value)}
              onFocus={() => setFilterFocused(true)}
              onBlur={() => setFilterFocused(false)}
              onCompositionStart={() => {
                filterComposingRef.current = true;
              }}
              onCompositionEnd={() => {
                filterComposingRef.current = false;
              }}
              onKeyDown={(e) => {
                if (filterComposingRef.current || isImeComposingEvent(e.nativeEvent)) return;
                if (e.key === "Escape" && projectQuery) {
                  e.preventDefault();
                  e.stopPropagation();
                  setProjectQuery("");
                }
              }}
            />
            {filteredProjects.hasQuery && (
              <button
                type="button"
                id="zeus-project-filter-clear"
                aria-label={t("清除项目过滤")}
                title={t("清除项目过滤")}
                className="inline-flex size-4.5 shrink-0 cursor-pointer items-center justify-center rounded text-sidebar-muted-foreground transition-colors hover:bg-sidebar-row-selected hover:text-sidebar-foreground"
                onClick={() => {
                  setProjectQuery("");
                  filterInputRef.current?.focus();
                }}
              >
                <X className="size-3" />
              </button>
            )}
          </div>
        </div>
      )}

      {projects.length === 0 ? (
        <p className="px-2.5 py-1 text-xs text-sidebar-muted-foreground">
          {t("暂无注册项目")}
        </p>
      ) : filteredProjects.hasQuery && filteredProjects.totalMatched === 0 ? (
        <div
          id="zeus-project-filter-empty"
          className="flex flex-col items-start gap-1.5 rounded-lg px-2.5 py-2 text-xs text-sidebar-muted-foreground"
        >
          <span>{t("未找到匹配「{query}」的项目", { query: projectQuery.trim() })}</span>
          <button
            type="button"
            className="cursor-pointer rounded px-1.5 py-0.5 text-2xs font-medium text-primary transition-colors hover:bg-sidebar-row-hover"
            onClick={() => {
              setProjectQuery("");
              filterInputRef.current?.focus();
            }}
          >
            {t("清除过滤")}
          </button>
        </div>
      ) : (
        <>
          {activeProjects.length === 0 ? (
            !filteredProjects.hasQuery && (
              <p className="px-2.5 py-1 text-xs text-sidebar-muted-foreground">
                {t("暂无活跃项目")}
              </p>
            )
          ) : (
            <ul className="m-0 flex list-none flex-col gap-0.5 p-0" id="zeus-active-project-list">
              {activeProjects.map((proj) => renderProjectRow(proj, false))}
            </ul>
          )}

          {archivedProjects.length > 0 && (
            <div className="mt-1 flex flex-col gap-1" id="zeus-archived-projects-section">
              <div className="flex items-center px-2">
                <button
                  type="button"
                  id="zeus-archived-projects-toggle"
                  aria-expanded={showArchivedList}
                  className="inline-flex min-w-0 cursor-pointer items-center gap-1 whitespace-nowrap rounded px-0.5 py-0.5 text-3xs font-semibold uppercase tracking-wide text-sidebar-muted-foreground hover:text-sidebar-foreground"
                  onClick={() => {
                    if (filteredProjects.hasQuery) {
                      setArchivedFilterOverride((prev) => !(prev ?? archivedProjects.length > 0));
                    } else {
                      setArchivedOpen((prev) => !prev);
                    }
                  }}
                >
                  {showArchivedList ? (
                    <ChevronDown className="size-3 shrink-0" />
                  ) : (
                    <ChevronRight className="size-3 shrink-0" />
                  )}
                  <span className="truncate">{t("已归档项目")}</span>
                  <span className="shrink-0 font-mono text-3xs opacity-75">
                    ({archivedProjects.length})
                  </span>
                </button>
              </div>

              {showArchivedList && (
                <ul
                  className="m-0 flex list-none flex-col gap-0.5 p-0"
                  id="zeus-archived-project-list"
                >
                  {archivedProjects.map((proj) => renderProjectRow(proj, true))}
                </ul>
              )}
            </div>
          )}
        </>
      )}

      {menuProject &&
        typeof document !== "undefined" &&
        createPortal(
          <div
            ref={menuRef}
            role="menu"
            data-project-context-menu={menuProject.slug}
            aria-label={`${menuProject.name} ${t("项目操作")}`}
            tabIndex={-1}
            style={
              menuPos
                ? { left: `${menuPos.left}px`, top: `${menuPos.top}px` }
                : { left: "-9999px", top: "-9999px" }
            }
            onKeyDown={handleMenuKeyDown}
            className="fixed z-[var(--z-popover)] min-w-[196px] rounded-xl border border-border bg-popover p-1 text-popover-foreground shadow-popover outline-none"
          >
            <div className="flex items-center justify-between gap-2 px-2 py-1 text-3xs text-muted-foreground">
              <span className="truncate font-mono">@{menuProject.slug}</span>
              {rootBasename(menuProject.root_path) &&
                rootBasename(menuProject.root_path) !== menuProject.slug && (
                  <span className="max-w-[92px] truncate opacity-75" title={menuProject.root_path}>
                    {rootBasename(menuProject.root_path)}
                  </span>
                )}
            </div>
            <Separator className="my-1" />

            <button
              type="button"
              role="menuitem"
              data-project-action="rename"
              className="flex w-full cursor-pointer items-center gap-2 rounded-lg px-2 py-1.5 text-left text-xs text-popover-foreground outline-none transition-colors hover:bg-accent hover:text-accent-foreground focus-visible:bg-accent focus-visible:text-accent-foreground"
              onClick={() => beginRename(menuProject)}
            >
              <Pencil className="size-3.5 shrink-0 text-muted-foreground" />
              <span>{t("重命名")}</span>
            </button>

            {!menuProject.is_archived && (
              <button
                type="button"
                role="menuitem"
                data-project-action="open-rail"
                className="flex w-full cursor-pointer items-center gap-2 rounded-lg px-2 py-1.5 text-left text-xs text-popover-foreground outline-none transition-colors hover:bg-accent hover:text-accent-foreground focus-visible:bg-accent focus-visible:text-accent-foreground"
                onClick={() => {
                  closeInteraction();
                  onOpenProjectRail(menuProject.slug);
                }}
              >
                <PanelRightOpen className="size-3.5 shrink-0 text-muted-foreground" />
                <span>{t("打开同项目历史问答")}</span>
              </button>
            )}

            <button
              type="button"
              role="menuitem"
              data-project-action="open-runs"
              className="flex w-full cursor-pointer items-center gap-2 rounded-lg px-2 py-1.5 text-left text-xs text-popover-foreground outline-none transition-colors hover:bg-accent hover:text-accent-foreground focus-visible:bg-accent focus-visible:text-accent-foreground"
              onClick={() => {
                closeInteraction();
                onOpenProjectRuns(menuProject.slug);
              }}
            >
              <ArrowUpRight className="size-3.5 shrink-0 text-muted-foreground" />
              <span>{t("查看项目运行")}</span>
            </button>

            <Separator className="my-1" />

            {menuProject.is_archived ? (
              <button
                type="button"
                role="menuitem"
                data-project-action="unarchive"
                className="flex w-full cursor-pointer items-center gap-2 rounded-lg px-2 py-1.5 text-left text-xs text-primary outline-none transition-colors hover:bg-accent focus-visible:bg-accent"
                onClick={() => void executeUnarchive(menuProject)}
              >
                <ArchiveRestore className="size-3.5 shrink-0" />
                <span>{t("恢复项目")}</span>
              </button>
            ) : (
              <button
                type="button"
                role="menuitem"
                data-project-action="archive"
                className="flex w-full cursor-pointer items-center gap-2 rounded-lg px-2 py-1.5 text-left text-xs text-warning-foreground outline-none transition-colors hover:bg-warning-surface focus-visible:bg-warning-surface"
                onClick={() => requestArchive(menuProject)}
              >
                <Archive className="size-3.5 shrink-0 text-warning" />
                <span>{t("归档项目")}</span>
              </button>
            )}
          </div>,
          document.body,
        )}
    </section>
  );
}

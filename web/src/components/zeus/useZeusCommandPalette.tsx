import {
  Eraser,
  FolderGit2,
  History,
  Keyboard,
  Languages,
  Layers,
  MessageSquare,
  Moon,
  Settings,
  Sparkles,
  StickyNote,
  Sun,
  Terminal,
} from "lucide-react";
import { useEffect, useMemo, useRef, type Dispatch, type RefObject, type SetStateAction } from "react";

import type { ZeusProjectView, ZeusThreadSummary } from "../../api/zeusClient";
import { useI18n } from "../../i18n";
import { isCommandPaletteTrigger, isShortcutsHelpTrigger } from "../../lib/commandPalette";
import { SLASH_COMMANDS, type SlashCommandEntry } from "../../lib/composerUtils";
import type { ProjectRailMeta } from "../../lib/projectRailState";
import type { AppRoute } from "../../state/routes";
import type { Theme } from "../../state/workbench";
import type { CommandPaletteAction } from "../CommandPalette";
import { formatChapterDate } from "./helpers";
import type { NyxOpenRequest } from "./types";

export interface UseZeusCommandPaletteArgs {
  activeMode: "zeus" | "context" | "settings";
  theme: Theme;
  threadId?: string;
  headThreadId: string | null;
  isFocusedHistorical: boolean;
  canHandoff: boolean;
  handingOff: boolean;
  isThreadBusyForHandoff: boolean;
  draftLength: number;
  pastedTextsLength: number;
  composerAttachmentsLength: number;
  projectRailSlug: string | null;
  projects: ZeusProjectView[];
  threads: ZeusThreadSummary[];
  commandPaletteOpen: boolean;
  composerRef: RefObject<HTMLTextAreaElement | null>;
  setCommandPaletteOpen: Dispatch<SetStateAction<boolean>>;
  setShortcutsOpen: Dispatch<SetStateAction<boolean>>;
  setMoreMenuOpen: Dispatch<SetStateAction<boolean>>;
  onNavigate: (route: AppRoute, options?: { replace?: boolean }) => void;
  onOpenNyx: (req?: NyxOpenRequest) => void;
  onToggleTheme: () => void;
  onOpenProjectRail: (slug: string, meta?: ProjectRailMeta) => void;
  onClearComposer: () => void;
  applySlashCommand: (entry: SlashCommandEntry, mode: "complete" | "execute") => void;
  handleHandoffChapter: () => Promise<void>;
  handleSelectChapter: (th: ZeusThreadSummary) => void;
}

export function useZeusCommandPalette({
  activeMode,
  theme,
  threadId,
  headThreadId,
  isFocusedHistorical,
  canHandoff,
  handingOff,
  isThreadBusyForHandoff,
  draftLength,
  pastedTextsLength,
  composerAttachmentsLength,
  projectRailSlug,
  projects,
  threads,
  commandPaletteOpen,
  composerRef,
  setCommandPaletteOpen,
  setShortcutsOpen,
  setMoreMenuOpen,
  onNavigate,
  onOpenNyx,
  onToggleTheme,
  onOpenProjectRail,
  onClearComposer,
  applySlashCommand,
  handleHandoffChapter,
  handleSelectChapter,
}: UseZeusCommandPaletteArgs): CommandPaletteAction[] {
  const { t, locale, toggleLocale } = useI18n();

  useEffect(() => {
    const onGlobalKeyDown = (event: KeyboardEvent) => {
      if (isCommandPaletteTrigger(event)) {
        event.preventDefault();
        setMoreMenuOpen(false);
        setShortcutsOpen(false);
        setCommandPaletteOpen((prev) => !prev);
        return;
      }
      if (!commandPaletteOpen && isShortcutsHelpTrigger(event, event.target as HTMLElement | null)) {
        event.preventDefault();
        setMoreMenuOpen(false);
        setShortcutsOpen((prev) => !prev);
      }
    };
    window.addEventListener("keydown", onGlobalKeyDown, true);
    return () => window.removeEventListener("keydown", onGlobalKeyDown, true);
  }, [commandPaletteOpen, setCommandPaletteOpen, setMoreMenuOpen, setShortcutsOpen]);

  const paletteHandlersRef = useRef({
    applySlashCommand,
    handleHandoffChapter,
    handleSelectChapter,
  });
  paletteHandlersRef.current = {
    applySlashCommand,
    handleHandoffChapter,
    handleSelectChapter,
  };

  return useMemo<CommandPaletteAction[]>(() => {
    const items: CommandPaletteAction[] = [
      {
        id: "nav-zeus",
        category: "navigation",
        title: t("Zeus · 主控对话"),
        subtitle: t("返回连续主控对话工作面"),
        keywords: ["zeus", "home", "chat", "主控", "对话", "首页"],
        active: activeMode === "zeus",
        icon: <MessageSquare className="size-3.5" />,
        onSelect: () => {
          onNavigate({ kind: "zeus" });
          window.setTimeout(() => composerRef.current?.focus(), 0);
        },
      },
      {
        id: "nav-nyx",
        category: "navigation",
        title: t("记忆与上下文 (Nyx Context)"),
        subtitle: t("查看与编辑跨项目记忆便签、用户偏好与经验规则"),
        keywords: ["nyx", "context", "memory", "notes", "记忆", "上下文", "便签"],
        active: activeMode === "context",
        icon: <StickyNote className="size-3.5" />,
        onSelect: () => onOpenNyx(),
      },
      {
        id: "nav-runs",
        category: "navigation",
        title: t("全部运行 (Runs)"),
        subtitle: t("查看并追踪全部工作流与代理运行记录"),
        keywords: ["runs", "ariadne", "tasks", "pipeline", "运行", "任务", "全部运行"],
        icon: <Layers className="size-3.5" />,
        onSelect: () => onNavigate({ kind: "runs" }),
      },
      {
        id: "nav-settings",
        category: "navigation",
        title: t("工作台设置 (Settings)"),
        subtitle: t("配置默认模型、发送快捷键与外观主题"),
        keywords: ["settings", "preferences", "model", "config", "设置", "偏好", "模型"],
        active: activeMode === "settings",
        icon: <Settings className="size-3.5" />,
        onSelect: () => onNavigate({ kind: "settings" }),
      },
      {
        id: "action-toggle-theme",
        category: "actions",
        title: theme === "dark" ? t("切换到浅色主题") : t("切换到深色主题"),
        subtitle:
          theme === "dark"
            ? t("当前为曜石深色，切换为暖石浅色外观")
            : t("当前为暖石浅色，切换为曜石深色外观"),
        keywords: ["theme", "dark", "light", "appearance", "主题", "深色", "浅色", "亮色", "暗色"],
        icon: theme === "dark" ? <Sun className="size-3.5" /> : <Moon className="size-3.5" />,
        onSelect: () => onToggleTheme(),
      },
      {
        id: "action-toggle-locale",
        category: "actions",
        title: locale === "zh" ? t("切换为英文界面") : t("切换为简体中文"),
        subtitle: locale === "zh" ? "Switch UI language to English" : "切换工作台界面语言为简体中文",
        keywords: ["language", "locale", "english", "chinese", "en", "zh", "语言", "中英文", "英文", "中文"],
        badge: locale === "zh" ? "ZH → EN" : "EN → ZH",
        icon: <Languages className="size-3.5" />,
        onSelect: () => toggleLocale(),
      },
      {
        id: "action-new-conversation",
        category: "actions",
        title: canHandoff ? t("新建对话（阶段交接）") : t("新建对话"),
        subtitle: canHandoff
          ? t("保存当前阶段交接摘要并开启全新对话章节")
          : t("回到 Zeus 主控对话并聚焦输入框"),
        keywords: ["new", "handoff", "conversation", "chapter", "新建", "对话", "交接", "新章节"],
        disabled: canHandoff && (handingOff || isThreadBusyForHandoff),
        icon: <Sparkles className="size-3.5" />,
        onSelect: () => {
          if (canHandoff && !handingOff && !isThreadBusyForHandoff) {
            void paletteHandlersRef.current.handleHandoffChapter();
          } else {
            onNavigate({ kind: "zeus" });
            window.setTimeout(() => composerRef.current?.focus(), 0);
          }
        },
      },
      {
        id: "action-clear-composer",
        category: "actions",
        title: t("清空当前输入"),
        subtitle: t("清除草稿文本、折叠粘贴胶囊与待发图片附件"),
        keywords: ["clear", "reset", "draft", "composer", "清空", "输入", "草稿"],
        disabled:
          draftLength === 0 && pastedTextsLength === 0 && composerAttachmentsLength === 0,
        icon: <Eraser className="size-3.5" />,
        onSelect: onClearComposer,
      },
      {
        id: "action-shortcuts",
        category: "actions",
        title: t("打开快捷键速查表"),
        subtitle: t("查看当前全部已生效的键盘快捷键与发送键设置"),
        keywords: ["shortcuts", "keyboard", "keys", "help", "hotkeys", "快捷键", "帮助", "速查"],
        shortcut: ["?"],
        icon: <Keyboard className="size-3.5" />,
        onSelect: () => setShortcutsOpen(true),
      },
    ];

    for (const proj of projects) {
      items.push({
        id: `project-${proj.slug}`,
        category: "projects",
        title: proj.name,
        subtitle: proj.is_archived
          ? t("已归档 · 打开项目运行记录 (@{slug})", { slug: proj.slug })
          : t("切换至项目上下文抽屉 (@{slug})", { slug: proj.slug }),
        keywords: [proj.slug, proj.name, "project", "项目", proj.is_archived ? "archived" : "active"],
        badge: proj.is_archived ? t("已归档") : `@${proj.slug}`,
        active: !proj.is_archived && projectRailSlug === proj.slug && activeMode === "zeus",
        icon: <FolderGit2 className="size-3.5" />,
        onSelect: () => {
          if (proj.is_archived) {
            onNavigate({ kind: "runs", projectSlug: proj.slug });
          } else {
            if (activeMode !== "zeus") onNavigate({ kind: "zeus" });
            onOpenProjectRail(proj.slug, { autoPulled: false });
          }
        },
      });
    }

    for (const th of threads) {
      const isSelected =
        activeMode === "zeus" &&
        (isFocusedHistorical ? th.thread_id === threadId : th.thread_id === headThreadId);
      items.push({
        id: `chapter-${th.thread_id}`,
        category: "chapters",
        title: th.title,
        subtitle: formatChapterDate(th.updated_at),
        keywords: [th.title, th.thread_id, "chapter", "thread", "history", "章节", "历史"],
        active: isSelected,
        icon: <History className="size-3.5" />,
        onSelect: () => paletteHandlersRef.current.handleSelectChapter(th),
      });
    }

    for (const entry of SLASH_COMMANDS) {
      items.push({
        id: `slash-${entry.id}`,
        category: "slash",
        title: entry.argsHintKey ? `${entry.command} ${t(entry.argsHintKey)}` : entry.command,
        subtitle: t(entry.descriptionKey),
        keywords: [entry.command, entry.id, "slash", "command", "斜杠", "命令"],
        badge: entry.kind === "template" ? t("快捷模板") : t("命令"),
        icon: <Terminal className="size-3.5" />,
        onSelect: () => {
          if (entry.id === "context") {
            onOpenNyx();
            return;
          }
          if (entry.id === "runs") {
            onNavigate({ kind: "runs" });
            return;
          }
          if (entry.id === "settings") {
            onNavigate({ kind: "settings" });
            return;
          }
          if (activeMode !== "zeus") {
            onNavigate({ kind: "zeus" });
          }
          paletteHandlersRef.current.applySlashCommand(entry, "complete");
        },
      });
    }

    return items;
  }, [
    activeMode,
    canHandoff,
    composerAttachmentsLength,
    composerRef,
    draftLength,
    handingOff,
    headThreadId,
    isFocusedHistorical,
    isThreadBusyForHandoff,
    locale,
    onClearComposer,
    onNavigate,
    onOpenNyx,
    onOpenProjectRail,
    onToggleTheme,
    pastedTextsLength,
    projectRailSlug,
    projects,
    setShortcutsOpen,
    t,
    theme,
    threadId,
    threads,
    toggleLocale,
  ]);
}

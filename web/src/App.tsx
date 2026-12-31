import { Keyboard, Languages, Layers, MessageSquare, Moon, Settings, StickyNote, Sun } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useMemo, useState } from "react";

import { useZeusStream } from "./api/useZeusStream";
import type { ZeusDelegationView, ZeusStreamSnapshot } from "./api/zeusClient";
import { AriadneRunDetail } from "./components/AriadneRunDetail";
import { BackgroundNotificationCoordinator } from "./components/BackgroundNotificationCoordinator";
import { CommandPalette, type CommandPaletteAction } from "./components/CommandPalette";
import { NewRunDialog, Toast } from "./components/Dialogs";
import { RunsIndexView } from "./components/RunsIndexView";
import { ShortcutsDialog } from "./components/ShortcutsDialog";
import { WorkflowLibrary, type LibraryOptions } from "./components/WorkflowLibrary";
import { WorkspaceDialog } from "./components/WorkspaceDialog";
import { ZeusShell, type NyxOpenRequest } from "./components/ZeusShell";
import { useI18n } from "./i18n";
import { isCommandPaletteTrigger, isShortcutsHelpTrigger } from "./lib/commandPalette";
import { useAppRoute } from "./state/routes";
import { markRunReadAndVisited, markRunUnread } from "./state/unreadRuns";
import { useWorkbench, type Workbench } from "./state/workbench";

export function App({ workbench }: { workbench: Workbench }) {
  const { t, locale, toggleLocale } = useI18n();
  const state = useWorkbench(workbench);
  const { route, navigate } = useAppRoute();
  const [workflowLibrary, setWorkflowLibrary] = useState<LibraryOptions | null>(null);
  const [pendingNyxSearch, setPendingNyxSearch] = useState<string | undefined>(undefined);
  const [pendingNyxDocRef, setPendingNyxDocRef] = useState<string | undefined>(undefined);
  const [globalPaletteOpen, setGlobalPaletteOpen] = useState(false);
  const [globalShortcutsOpen, setGlobalShortcutsOpen] = useState(false);
  const [zeusSnapshot, setZeusSnapshot] = useState<ZeusStreamSnapshot | null>(null);
  const [zeusExtraDelegations, setZeusExtraDelegations] = useState<
    readonly ZeusDelegationView[] | undefined
  >(undefined);
  const [pendingFocusEscalationDock, setPendingFocusEscalationDock] = useState(false);

  const handleZeusStreamSnapshot = useCallback(
    (snapshot: ZeusStreamSnapshot | null, extraDelegations?: readonly ZeusDelegationView[]) => {
      if (snapshot) setZeusSnapshot(snapshot);
      setZeusExtraDelegations(extraDelegations);
    },
    [],
  );

  const handleFocusEscalationDock = useCallback(() => {
    setPendingFocusEscalationDock(true);
  }, []);

  const handleConsumeFocusEscalationDock = useCallback(() => {
    setPendingFocusEscalationDock(false);
  }, []);

  const openNyx = useCallback(
    (req?: NyxOpenRequest) => {
      setPendingNyxSearch(req?.searchQuery);
      setPendingNyxDocRef(req?.docRef);
      navigate({ kind: "context", docRef: req?.docRef });
    },
    [navigate],
  );

  const consumeContextDeepLink = useCallback(() => {
    setPendingNyxSearch(undefined);
    setPendingNyxDocRef(undefined);
  }, []);

  useEffect(() => {
    workbench.syncFromRoute(route);
    if (route.kind === "run") {
      markRunReadAndVisited(route.runId);
    }
  }, [route, workbench]);

  const isZeusWorkspace =
    route.kind === "zeus" || route.kind === "context" || route.kind === "settings";

  // Keep a single lightweight Zeus stream alive while viewing L2 (/runs or /runs/:id)
  // so background completion & approval notifications remain active without duplicating
  // the stream when ZeusShell is mounted.
  useZeusStream(
    {
      apply: (snapshot) => {
        setZeusSnapshot(snapshot);
        setZeusExtraDelegations(undefined);
      },
    },
    { enabled: !isZeusWorkspace, sse: workbench.sse },
  );

  useEffect(() => {
    if (isZeusWorkspace) {
      setGlobalPaletteOpen(false);
      setGlobalShortcutsOpen(false);
      return;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (isCommandPaletteTrigger(event)) {
        event.preventDefault();
        setGlobalShortcutsOpen(false);
        setGlobalPaletteOpen((prev) => !prev);
        return;
      }
      if (!globalPaletteOpen && isShortcutsHelpTrigger(event, event.target as HTMLElement | null)) {
        event.preventDefault();
        setGlobalShortcutsOpen((prev) => !prev);
      }
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [globalPaletteOpen, isZeusWorkspace]);

  const globalCommands = useMemo<CommandPaletteAction[]>(() => {
    if (isZeusWorkspace) return [];
    return [
      {
        id: "nav-zeus",
        category: "navigation",
        title: t("Zeus · 主控对话"),
        subtitle: t("返回连续主控对话工作面"),
        keywords: ["zeus", "home", "chat", "主控", "对话"],
        icon: <MessageSquare className="size-3.5" />,
        onSelect: () => navigate({ kind: "zeus" }),
      },
      {
        id: "nav-nyx",
        category: "navigation",
        title: t("记忆与上下文 (Nyx Context)"),
        subtitle: t("查看与编辑跨项目记忆便签、用户偏好与经验规则"),
        keywords: ["nyx", "context", "memory", "记忆", "上下文"],
        icon: <StickyNote className="size-3.5" />,
        onSelect: () => openNyx(),
      },
      {
        id: "nav-runs",
        category: "navigation",
        title: t("全部运行 (Runs)"),
        subtitle: t("查看并追踪全部工作流与代理运行记录"),
        keywords: ["runs", "ariadne", "运行", "全部运行"],
        active: route.kind === "runs",
        icon: <Layers className="size-3.5" />,
        onSelect: () => navigate({ kind: "runs" }),
      },
      {
        id: "nav-settings",
        category: "navigation",
        title: t("工作台设置 (Settings)"),
        subtitle: t("配置默认模型、发送快捷键与外观主题"),
        keywords: ["settings", "preferences", "设置", "偏好"],
        icon: <Settings className="size-3.5" />,
        onSelect: () => navigate({ kind: "settings" }),
      },
      {
        id: "action-toggle-theme",
        category: "actions",
        title: state.theme === "dark" ? t("切换到浅色主题") : t("切换到深色主题"),
        keywords: ["theme", "dark", "light", "主题", "深色", "浅色"],
        icon: state.theme === "dark" ? <Sun className="size-3.5" /> : <Moon className="size-3.5" />,
        onSelect: () => workbench.toggleTheme(),
      },
      {
        id: "action-toggle-locale",
        category: "actions",
        title: locale === "zh" ? t("切换为英文界面") : t("切换为简体中文"),
        keywords: ["language", "locale", "en", "zh", "语言", "中英文"],
        badge: locale === "zh" ? "ZH → EN" : "EN → ZH",
        icon: <Languages className="size-3.5" />,
        onSelect: () => toggleLocale(),
      },
      {
        id: "action-shortcuts",
        category: "actions",
        title: t("打开快捷键速查表"),
        keywords: ["shortcuts", "keyboard", "help", "快捷键", "帮助"],
        shortcut: ["?"],
        icon: <Keyboard className="size-3.5" />,
        onSelect: () => setGlobalShortcutsOpen(true),
      },
    ];
  }, [isZeusWorkspace, locale, navigate, openNyx, route.kind, state.theme, t, toggleLocale, workbench]);

  useLayoutEffect(() => {
    document.body.dataset.surface =
      route.kind === "run" ? "oracle" : route.kind === "runs" ? "runs" : "zeus";
    document.body.dataset.dock =
      route.kind === "run" && state.dockOpen ? "open" : "closed";
  });

  return (
    <>
      <BackgroundNotificationCoordinator
        snapshot={zeusSnapshot}
        extraDelegations={zeusExtraDelegations}
        onNavigate={navigate}
        onFocusEscalationDock={handleFocusEscalationDock}
        onUnreadRunDetected={markRunUnread}
        onMarkRunVisited={markRunReadAndVisited}
      />

      {isZeusWorkspace && (
        <ZeusShell
          activeMode={route.kind}
          threadId={route.kind === "zeus" ? route.threadId : undefined}
          contextDocRef={
            route.kind === "context" ? route.docRef ?? pendingNyxDocRef : undefined
          }
          contextSearchQuery={route.kind === "context" ? pendingNyxSearch : undefined}
          onConsumeContextDeepLink={consumeContextDeepLink}
          sse={workbench.sse}
          theme={state.theme}
          onToggleTheme={() => workbench.toggleTheme()}
          onSetTheme={(next) => workbench.setTheme(next)}
          onNavigate={navigate}
          onOpenNyx={openNyx}
          onStreamSnapshotChange={handleZeusStreamSnapshot}
          pendingFocusEscalationDock={pendingFocusEscalationDock}
          onConsumeFocusEscalationDock={handleConsumeFocusEscalationDock}
          onToast={(message) => workbench.toast(message)}
        />
      )}

      {route.kind === "run" && (
        <AriadneRunDetail
          runId={route.runId}
          workbench={workbench}
          state={state}
          onNavigate={navigate}
          onOpenNyx={openNyx}
        />
      )}

      {route.kind === "runs" && (
        <RunsIndexView
          projectSlug={route.projectSlug}
          workbench={workbench}
          state={state}
          onNavigate={navigate}
          onOpenNyx={openNyx}
          onBrowseWorkflows={() => setWorkflowLibrary({})}
        />
      )}

      <WorkspaceDialog workbench={workbench} state={state} />
      <NewRunDialog
        workbench={workbench}
        state={state}
        onBrowseWorkflows={setWorkflowLibrary}
      />
      {workflowLibrary && (
        <WorkflowLibrary {...workflowLibrary} onClose={() => setWorkflowLibrary(null)} />
      )}
      {!isZeusWorkspace && (
        <>
          <CommandPalette
            open={globalPaletteOpen}
            onClose={() => setGlobalPaletteOpen(false)}
            commands={globalCommands}
          />
          <ShortcutsDialog
            open={globalShortcutsOpen}
            onClose={() => setGlobalShortcutsOpen(false)}
            onOpenSettings={() => navigate({ kind: "settings" })}
          />
        </>
      )}
      <Toast state={state} />
    </>
  );
}

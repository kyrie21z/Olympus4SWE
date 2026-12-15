import { useCallback, useEffect, useLayoutEffect, useState } from "react";

import { AriadneRunDetail } from "./components/AriadneRunDetail";
import { NewRunDialog, Toast } from "./components/Dialogs";
import { NyxContextDrawer } from "./components/NyxContextDrawer";
import { RunsIndexView } from "./components/RunsIndexView";
import { WorkflowLibrary, type LibraryOptions } from "./components/WorkflowLibrary";
import { WorkspaceDialog } from "./components/WorkspaceDialog";
import { ZeusShell, type NyxOpenRequest } from "./components/ZeusShell";
import { useAppRoute } from "./state/routes";
import { useWorkbench, type Workbench } from "./state/workbench";

export function App({ workbench }: { workbench: Workbench }) {
  const state = useWorkbench(workbench);
  const { route, navigate } = useAppRoute();
  const [workflowLibrary, setWorkflowLibrary] = useState<LibraryOptions | null>(null);
  const [nyxOpen, setNyxOpen] = useState(false);
  const [nyxRequest, setNyxRequest] = useState<NyxOpenRequest | null>(null);

  const openNyx = useCallback((req?: NyxOpenRequest) => {
    setNyxRequest(req ? { ...req } : null);
    setNyxOpen(true);
  }, []);

  useEffect(() => {
    workbench.syncFromRoute(route);
  }, [route, workbench]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setNyxOpen((prev) => {
          if (!prev) setNyxRequest(null);
          return !prev;
        });
      }
    };
    document.addEventListener("keydown", onKeyDown, true);
    return () => document.removeEventListener("keydown", onKeyDown, true);
  }, []);

  useLayoutEffect(() => {
    document.body.dataset.surface =
      route.kind === "run" ? "oracle" : route.kind === "runs" ? "runs" : "zeus";
    document.body.dataset.dock =
      route.kind === "run" && state.dockOpen ? "open" : "closed";
  });

  return (
    <>
      {route.kind === "zeus" && (
        <ZeusShell
          threadId={route.threadId}
          sse={workbench.sse}
          theme={state.theme}
          onToggleTheme={() => workbench.toggleTheme()}
          onNavigate={navigate}
          onOpenNyx={openNyx}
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

      <NyxContextDrawer
        open={nyxOpen}
        request={nyxRequest}
        onClose={() => setNyxOpen(false)}
        onBackToZeus={route.kind !== "zeus" ? () => navigate({ kind: "zeus" }) : undefined}
      />

      <WorkspaceDialog workbench={workbench} state={state} />
      <NewRunDialog
        workbench={workbench}
        state={state}
        onBrowseWorkflows={setWorkflowLibrary}
      />
      {workflowLibrary && (
        <WorkflowLibrary {...workflowLibrary} onClose={() => setWorkflowLibrary(null)} />
      )}
      <Toast state={state} />
    </>
  );
}

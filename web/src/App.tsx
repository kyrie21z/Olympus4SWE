import { useCallback, useEffect, useLayoutEffect, useState } from "react";

import { AriadneRunDetail } from "./components/AriadneRunDetail";
import { NewRunDialog, Toast } from "./components/Dialogs";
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
  const [pendingNyxSearch, setPendingNyxSearch] = useState<string | undefined>(undefined);
  const [pendingNyxDocRef, setPendingNyxDocRef] = useState<string | undefined>(undefined);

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
  }, [route, workbench]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        if (route.kind === "context") {
          navigate({ kind: "zeus" });
        } else {
          setPendingNyxSearch(undefined);
          setPendingNyxDocRef(undefined);
          navigate({ kind: "context" });
        }
      }
    };
    document.addEventListener("keydown", onKeyDown, true);
    return () => document.removeEventListener("keydown", onKeyDown, true);
  }, [navigate, route.kind]);

  useLayoutEffect(() => {
    document.body.dataset.surface =
      route.kind === "run" ? "oracle" : route.kind === "runs" ? "runs" : "zeus";
    document.body.dataset.dock =
      route.kind === "run" && state.dockOpen ? "open" : "closed";
  });

  const isZeusWorkspace =
    route.kind === "zeus" || route.kind === "context" || route.kind === "settings";

  return (
    <>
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
      <Toast state={state} />
    </>
  );
}

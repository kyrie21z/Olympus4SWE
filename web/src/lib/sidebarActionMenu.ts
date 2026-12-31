/*
 * Pure sidebar context/hover action menu builders.
 * Adapted from pingdotgg/t3code (MIT License, Copyright (c) 2026 T3 Tools Inc.)
 * apps/web/src/components/threadActionMenu.logic.ts.
 */

export type ProjectMenuActionId =
  | "mention-project"
  | "open-rail"
  | "open-runs"
  | "copy-path"
  | "change-icon"
  | "rename"
  | "archive"
  | "unarchive";

export type RunMenuActionId =
  | "open-run"
  | "copy-run-id"
  | "copy-path"
  | "mention-project"
  | "open-runs";

export interface SidebarActionMenuItem<TId extends string> {
  readonly id: TId;
  readonly label: string;
  readonly tone?: "default" | "primary" | "warning";
  readonly separatorBefore?: boolean;
}

export function buildProjectActionMenuItems(project: {
  readonly is_archived: boolean;
  readonly root_path?: string | null;
}): readonly SidebarActionMenuItem<ProjectMenuActionId>[] {
  const items: SidebarActionMenuItem<ProjectMenuActionId>[] = [];
  if (!project.is_archived) {
    items.push({ id: "mention-project", label: "新建项目对话" });
    items.push({ id: "open-rail", label: "打开同项目历史问答" });
  }
  items.push({ id: "open-runs", label: "查看全部运行" });
  if (project.root_path && project.root_path.trim().length > 0) {
    items.push({ id: "copy-path", label: "复制路径" });
  }
  items.push({ id: "change-icon", label: "更改图标...", separatorBefore: true });
  items.push({ id: "rename", label: "重命名" });
  if (project.is_archived) {
    items.push({ id: "unarchive", label: "恢复项目", tone: "primary" });
  } else {
    items.push({ id: "archive", label: "归档项目", tone: "warning" });
  }
  return items;
}

export function buildRunActionMenuItems(project: {
  readonly is_archived: boolean;
  readonly root_path?: string | null;
}): readonly SidebarActionMenuItem<RunMenuActionId>[] {
  const items: SidebarActionMenuItem<RunMenuActionId>[] = [
    { id: "open-run", label: "打开运行详情" },
    { id: "copy-run-id", label: "复制 Run ID" },
  ];
  if (project.root_path && project.root_path.trim().length > 0) {
    items.push({ id: "copy-path", label: "复制路径" });
  }
  if (!project.is_archived) {
    items.push({
      id: "mention-project",
      label: "新建项目对话",
      separatorBefore: true,
    });
  }
  items.push({
    id: "open-runs",
    label: "查看全部运行",
    separatorBefore: project.is_archived,
  });
  return items;
}

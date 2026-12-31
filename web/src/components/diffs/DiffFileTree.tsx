import {
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  FileCode2,
  Folder,
  FolderOpen,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import type { ProjectGitDiffFileView } from "../../api/zeusClient";
import { useT } from "../../i18n";
import { copyTextToClipboard } from "../../lib/clipboard";
import { cn } from "../../lib/cn";
import {
  buildDiffFileTree,
  getCollapsedDirs,
  toggleCollapsedDir,
  type DiffFileTreeNode,
} from "../../lib/diffFileTree";

export interface DiffFileTreeProps {
  files: readonly ProjectGitDiffFileView[];
  expansionKey: string;
  selectedPath: string | null;
  onSelectFile: (path: string) => void;
}

function statusLetter(status: ProjectGitDiffFileView["status"]): string {
  switch (status) {
    case "added":
      return "A";
    case "deleted":
      return "D";
    case "renamed":
      return "R";
    case "untracked":
      return "U";
    case "copied":
      return "C";
    case "unmerged":
      return "!";
    default:
      return "M";
  }
}

function statusColorClass(status: ProjectGitDiffFileView["status"]): string {
  switch (status) {
    case "added":
    case "untracked":
      return "text-[var(--ok)]";
    case "deleted":
    case "unmerged":
      return "text-[var(--bad)]";
    default:
      return "text-[var(--warn)]";
  }
}

export function DiffFileTree({
  files,
  expansionKey,
  selectedPath,
  onSelectFile,
}: DiffFileTreeProps) {
  const t = useT();
  const nodes = useMemo(
    () => buildDiffFileTree(files, { flattenEmptyDirectories: true }),
    [files],
  );
  const [collapsedDirs, setCollapsedDirs] = useState<Set<string>>(() =>
    getCollapsedDirs(expansionKey),
  );
  const [copiedPath, setCopiedPath] = useState<string | null>(null);
  const copyTimerRef = useRef<number | null>(null);
  const copyAttemptRef = useRef(0);

  useEffect(() => {
    setCollapsedDirs(getCollapsedDirs(expansionKey));
  }, [expansionKey]);

  useEffect(() => {
    return () => {
      copyAttemptRef.current += 1;
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
        copyTimerRef.current = null;
      }
    };
  }, []);

  const handleToggleDir = (dirPath: string) => {
    setCollapsedDirs(toggleCollapsedDir(expansionKey, dirPath));
  };

  const handleCopyPath = async (path: string) => {
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = null;
    }
    const attemptId = ++copyAttemptRef.current;
    let ok = false;
    try {
      ok = await copyTextToClipboard(path);
    } catch {
      ok = false;
    }
    if (!ok || attemptId !== copyAttemptRef.current) return;
    setCopiedPath(path);
    copyTimerRef.current = window.setTimeout(() => {
      if (attemptId === copyAttemptRef.current) {
        setCopiedPath((cur) => (cur === path ? null : cur));
      }
      copyTimerRef.current = null;
    }, 1500);
  };

  const renderNodes = (
    items: readonly DiffFileTreeNode<ProjectGitDiffFileView>[],
    depth: number,
  ) =>
    items.map((node) => {
      const paddingLeft = 8 + depth * 12;
      if (node.kind === "folder") {
        const isCollapsed = collapsedDirs.has(node.path);
        return (
          <div key={`folder:${node.path}`} className="min-w-0">
            <button
              type="button"
              data-diff-tree-folder={node.path}
              aria-expanded={!isCollapsed}
              onClick={() => handleToggleDir(node.path)}
              style={{ paddingLeft }}
              className="flex w-full min-w-0 cursor-pointer items-center gap-1.5 py-1 pr-2 text-left text-2xs text-muted-foreground transition-colors hover:bg-muted/50 hover:text-foreground"
            >
              {isCollapsed ? (
                <ChevronRight className="size-3 shrink-0 opacity-75" aria-hidden="true" />
              ) : (
                <ChevronDown className="size-3 shrink-0 opacity-75" aria-hidden="true" />
              )}
              {isCollapsed ? (
                <Folder className="size-3 shrink-0 opacity-75" aria-hidden="true" />
              ) : (
                <FolderOpen className="size-3 shrink-0 opacity-75" aria-hidden="true" />
              )}
              <span className="min-w-0 flex-1 truncate font-medium text-foreground/85">
                {node.name}
              </span>
              <span className="flex shrink-0 items-center gap-1 font-mono text-3xs tabular-nums">
                {node.additions > 0 && (
                  <span className="text-[var(--ok)]">+{node.additions}</span>
                )}
                {node.deletions > 0 && (
                  <span className="text-[var(--bad)]">-{node.deletions}</span>
                )}
              </span>
            </button>
            {!isCollapsed &&
              renderNodes(
                node.children as DiffFileTreeNode<ProjectGitDiffFileView>[],
                depth + 1,
              )}
          </div>
        );
      }

      const isSelected = selectedPath === node.path;
      const isCopied = copiedPath === node.path;
      const letter = statusLetter(node.file.status);

      return (
        <div
          key={`file:${node.path}`}
          style={{ paddingLeft }}
          className={cn(
            "group flex min-w-0 items-center gap-1.5 py-1 pr-1.5 transition-colors",
            isSelected
              ? "bg-accent/70 text-foreground"
              : "text-foreground/85 hover:bg-muted/45",
          )}
        >
          <button
            type="button"
            data-diff-tree-file={node.path}
            onClick={() => onSelectFile(node.path)}
            title={node.path}
            className="flex min-w-0 flex-1 cursor-pointer items-center gap-1.5 text-left text-2xs"
          >
            <span
              className={cn(
                "w-3 shrink-0 text-center font-mono text-3xs font-medium",
                statusColorClass(node.file.status),
              )}
              aria-label={node.file.status}
            >
              {letter}
            </span>
            <FileCode2
              className="size-3 shrink-0 text-muted-foreground/75"
              aria-hidden="true"
            />
            <span className="min-w-0 flex-1 truncate">{node.name}</span>
          </button>

          <span className="flex shrink-0 items-center gap-1 font-mono text-3xs tabular-nums">
            {node.additions > 0 && (
              <span className="text-[var(--ok)]">+{node.additions}</span>
            )}
            {node.deletions > 0 && (
              <span className="text-[var(--bad)]">-{node.deletions}</span>
            )}
          </span>

          <button
            type="button"
            data-diff-copy-path={node.path}
            data-keep-visible={isCopied ? "true" : undefined}
            onClick={() => void handleCopyPath(node.path)}
            aria-label={t("复制路径 {path}", { path: node.path })}
            title={isCopied ? t("已复制路径") : t("复制路径")}
            className={cn(
              "hover-reveal-opacity hit-area-diff-copy inline-flex size-5 shrink-0 cursor-pointer items-center justify-center rounded text-muted-foreground transition-[opacity,color,background-color,scale] duration-150 hover:bg-muted hover:text-foreground motion-safe:active:scale-[0.95]",
              isCopied && "opacity-100",
            )}
          >
            {isCopied ? (
              <Check className="size-3 text-[var(--ok)]" aria-hidden="true" />
            ) : (
              <Copy className="size-3" aria-hidden="true" />
            )}
          </button>
        </div>
      );
    });

  return (
    <div
      data-testid="diff-file-tree"
      role="tree"
      aria-label={t("变更文件树")}
      className="min-w-0 py-1"
    >
      {renderNodes(nodes, 0)}
    </div>
  );
}

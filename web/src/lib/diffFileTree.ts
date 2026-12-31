export interface DiffFileLike {
  path: string;
  old_path?: string | null;
  status: string;
  additions: number;
  deletions: number;
  is_binary: boolean;
  diff: string;
  truncated?: boolean;
  staged?: boolean;
  unstaged?: boolean;
}

export interface DiffFileTreeFolderNode {
  kind: "folder";
  name: string;
  path: string;
  children: DiffFileTreeNode[];
  additions: number;
  deletions: number;
  fileCount: number;
}

export interface DiffFileTreeFileNode<T extends DiffFileLike = DiffFileLike> {
  kind: "file";
  name: string;
  path: string;
  file: T;
  additions: number;
  deletions: number;
}

export type DiffFileTreeNode<T extends DiffFileLike = DiffFileLike> =
  | DiffFileTreeFolderNode
  | DiffFileTreeFileNode<T>;

export interface BuildDiffFileTreeOptions {
  flattenEmptyDirectories?: boolean;
}

export interface StorageLike {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
}

export interface ParsedUnifiedDiffLine {
  kind: "header" | "hunk" | "add" | "del" | "context";
  oldLine: number | null;
  newLine: number | null;
  text: string;
}

interface MutableFolderNode<T extends DiffFileLike> {
  name: string;
  path: string;
  folders: Map<string, MutableFolderNode<T>>;
  files: DiffFileTreeFileNode<T>[];
}

function createMutableFolder<T extends DiffFileLike>(
  name: string,
  path: string,
): MutableFolderNode<T> {
  return {
    name,
    path,
    folders: new Map(),
    files: [],
  };
}

function normalizePath(rawPath: string): string {
  return rawPath.replace(/\\/g, "/").replace(/^\/+/, "").replace(/\/+/g, "/");
}

function finalizeFolder<T extends DiffFileLike>(
  folder: MutableFolderNode<T>,
  flattenEmptyDirectories: boolean,
): DiffFileTreeFolderNode {
  const folderChildren: DiffFileTreeFolderNode[] = [];
  for (const child of folder.folders.values()) {
    folderChildren.push(finalizeFolder(child, flattenEmptyDirectories));
  }
  folderChildren.sort((a, b) => a.name.localeCompare(b.name));

  const fileChildren = [...folder.files].sort((a, b) => a.name.localeCompare(b.name));
  const children: DiffFileTreeNode<T>[] = [...folderChildren, ...fileChildren];

  let additions = 0;
  let deletions = 0;
  let fileCount = 0;
  for (const child of children) {
    additions += child.additions;
    deletions += child.deletions;
    fileCount += child.kind === "folder" ? child.fileCount : 1;
  }

  let node: DiffFileTreeFolderNode = {
    kind: "folder",
    name: folder.name,
    path: folder.path,
    children,
    additions,
    deletions,
    fileCount,
  };

  if (
    flattenEmptyDirectories &&
    node.children.length === 1 &&
    node.children[0].kind === "folder"
  ) {
    const onlyChild = node.children[0];
    node = {
      ...onlyChild,
      name: `${node.name}/${onlyChild.name}`,
    };
  }

  return node;
}

export function buildDiffFileTree<T extends DiffFileLike>(
  files: readonly T[],
  options: BuildDiffFileTreeOptions = {},
): DiffFileTreeNode<T>[] {
  const flattenEmptyDirectories = options.flattenEmptyDirectories ?? true;
  const root = createMutableFolder<T>("", "");

  for (const file of files) {
    const normalized = normalizePath(file.path);
    const segments = normalized.split("/").filter(Boolean);
    if (segments.length === 0) continue;

    let current = root;
    let currentPath = "";
    for (let i = 0; i < segments.length - 1; i += 1) {
      const seg = segments[i];
      currentPath = currentPath ? `${currentPath}/${seg}` : seg;
      let next = current.folders.get(seg);
      if (!next) {
        next = createMutableFolder<T>(seg, currentPath);
        current.folders.set(seg, next);
      }
      current = next;
    }

    const fileName = segments[segments.length - 1];
    current.files.push({
      kind: "file",
      name: fileName,
      path: normalized,
      file,
      additions: file.additions,
      deletions: file.deletions,
    });
  }

  const rootFolders: DiffFileTreeFolderNode[] = [];
  for (const child of root.folders.values()) {
    rootFolders.push(finalizeFolder(child, flattenEmptyDirectories));
  }
  rootFolders.sort((a, b) => a.name.localeCompare(b.name));

  const rootFiles = [...root.files].sort((a, b) => a.name.localeCompare(b.name));
  return [...rootFolders, ...rootFiles];
}

const COLLAPSED_STORAGE_PREFIX = "olympus.diffTree.collapsed.v1:";
const memoryCollapsedDirs = new Map<string, Set<string>>();

function resolveStorage(explicit?: StorageLike | null): StorageLike | null {
  if (explicit !== undefined) return explicit;
  try {
    if (typeof window !== "undefined" && window.localStorage) {
      return window.localStorage;
    }
  } catch {
    // ignore storage access restrictions
  }
  return null;
}

export function getCollapsedDirs(
  expansionKey: string,
  storage?: StorageLike | null,
): Set<string> {
  const store = resolveStorage(storage);
  if (store) {
    try {
      const raw = store.getItem(`${COLLAPSED_STORAGE_PREFIX}${expansionKey}`);
      if (raw) {
        const parsed: unknown = JSON.parse(raw);
        if (Array.isArray(parsed)) {
          const dirs = new Set(parsed.filter((item): item is string => typeof item === "string"));
          memoryCollapsedDirs.set(expansionKey, new Set(dirs));
          return dirs;
        }
      }
    } catch {
      // fall through to memory map
    }
  }
  const cached = memoryCollapsedDirs.get(expansionKey);
  return cached ? new Set(cached) : new Set<string>();
}

export function toggleCollapsedDir(
  expansionKey: string,
  dirPath: string,
  storage?: StorageLike | null,
): Set<string> {
  const next = getCollapsedDirs(expansionKey, storage);
  if (next.has(dirPath)) {
    next.delete(dirPath);
  } else {
    next.add(dirPath);
  }
  memoryCollapsedDirs.set(expansionKey, new Set(next));

  const store = resolveStorage(storage);
  if (store) {
    try {
      store.setItem(
        `${COLLAPSED_STORAGE_PREFIX}${expansionKey}`,
        JSON.stringify([...next].sort()),
      );
    } catch {
      // ignore quota/security errors
    }
  }
  return next;
}

export function clearCollapsedDirsCache(): void {
  memoryCollapsedDirs.clear();
}

const MAX_AUTO_EXPAND_LINES = 250;
const MAX_AUTO_EXPAND_BYTES = 16384;

export function shouldAutoCollapseDiff(
  file: Pick<DiffFileLike, "is_binary" | "diff" | "additions" | "deletions">,
): boolean {
  if (file.is_binary) return true;
  const text = file.diff ?? "";
  if (text.length > MAX_AUTO_EXPAND_BYTES) return true;
  const lineCount = text ? text.split("\n").length : 0;
  if (lineCount > MAX_AUTO_EXPAND_LINES) return true;
  if (file.additions + file.deletions > MAX_AUTO_EXPAND_LINES) return true;
  return false;
}

const HUNK_HEADER_RE = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/;

export function parseUnifiedDiffLines(diff: string): ParsedUnifiedDiffLine[] {
  if (!diff) return [];
  const rawLines = diff.replace(/\r\n/g, "\n").split("\n");
  if (rawLines.length > 0 && rawLines[rawLines.length - 1] === "") {
    rawLines.pop();
  }

  const parsed: ParsedUnifiedDiffLine[] = [];
  let oldLine: number | null = null;
  let newLine: number | null = null;
  let inHunk = false;

  for (const line of rawLines) {
    const hunkMatch = HUNK_HEADER_RE.exec(line);
    if (hunkMatch) {
      oldLine = Number.parseInt(hunkMatch[1], 10);
      newLine = Number.parseInt(hunkMatch[2], 10);
      inHunk = true;
      parsed.push({
        kind: "hunk",
        oldLine: null,
        newLine: null,
        text: line,
      });
      continue;
    }

    if (
      !inHunk &&
      (line.startsWith("diff --git ") ||
        line.startsWith("index ") ||
        line.startsWith("--- ") ||
        line.startsWith("+++ ") ||
        line.startsWith("new file mode") ||
        line.startsWith("deleted file mode") ||
        line.startsWith("rename from ") ||
        line.startsWith("rename to ") ||
        line.startsWith("old mode ") ||
        line.startsWith("new mode ") ||
        line.startsWith("similarity index ") ||
        line.startsWith("Binary files "))
    ) {
      parsed.push({
        kind: "header",
        oldLine: null,
        newLine: null,
        text: line,
      });
      continue;
    }

    if (line.startsWith("+") && !line.startsWith("+++ ")) {
      const currentNew = newLine;
      if (newLine !== null) newLine += 1;
      parsed.push({
        kind: "add",
        oldLine: null,
        newLine: currentNew,
        text: line,
      });
      continue;
    }

    if (line.startsWith("-") && !line.startsWith("--- ")) {
      const currentOld = oldLine;
      if (oldLine !== null) oldLine += 1;
      parsed.push({
        kind: "del",
        oldLine: currentOld,
        newLine: null,
        text: line,
      });
      continue;
    }

    if (line.startsWith("\\ No newline at end of file")) {
      parsed.push({
        kind: "header",
        oldLine: null,
        newLine: null,
        text: line,
      });
      continue;
    }

    const currentOld = oldLine;
    const currentNew = newLine;
    if (oldLine !== null) oldLine += 1;
    if (newLine !== null) newLine += 1;
    parsed.push({
      kind: "context",
      oldLine: currentOld,
      newLine: currentNew,
      text: line,
    });
  }

  return parsed;
}

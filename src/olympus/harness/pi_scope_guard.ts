/**
 * Olympus4SWE Pi scope guard.
 *
 * Fast in-loop feedback for `write` / `edit` calls whose target escapes the
 * task's authorized write scope or hits a forbidden shared-contract glob,
 * plus symlink-aware (`realpathSync`) blocking for masked out-of-repo
 * verification/holdout directories across read and write tools.
 *
 * The deterministic OS mount isolation (`bwrap`) and post-flight Diff Gate
 * remain authoritative: this extension helps the model self-correct early.
 */
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { fileURLToPath } from "node:url";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

function readList(name: string): string[] {
  try {
    const parsed = JSON.parse(process.env[name] ?? "[]");
    return Array.isArray(parsed) ? parsed.map(String).filter((item) => item.trim() !== "") : [];
  } catch {
    return [];
  }
}

function resolveRealPath(absPath: string): string {
  const lexical = path.resolve(absPath);
  let cursor = lexical;
  const tail: string[] = [];
  while (true) {
    try {
      const realBase = fs.realpathSync(cursor);
      return tail.length > 0 ? path.join(realBase, ...tail.reverse()) : realBase;
    } catch {
      const parent = path.dirname(cursor);
      if (parent === cursor) {
        return lexical;
      }
      tail.push(path.basename(cursor));
      cursor = parent;
    }
  }
}

const writeScope = readList("OLYMPUS_PI_WRITE_SCOPE");
const allowedAbsDirs = writeScope
  .filter((raw) => path.isAbsolute(raw.trim()))
  .map((raw) => resolveRealPath(raw.trim()));
const relWriteScope = writeScope.filter((raw) => !path.isAbsolute(raw.trim()));
const forbiddenGlobs = readList("OLYMPUS_PI_FORBIDDEN_GLOBS");
const forbiddenAbsPaths = readList("OLYMPUS_PI_FORBIDDEN_ABS_PATHS").map((raw) =>
  resolveRealPath(raw.trim()),
);
// Strict scope stays on for concurrent waves; single-task/serial turns still hard-block
// workspace escapes and forbiddenGlobs but may touch adjacent non-forbidden repo files.
const strictScope = process.env.OLYMPUS_PI_STRICT_SCOPE !== "0";
const workspaceRoot = (() => {
  try {
    return fs.realpathSync(process.cwd());
  } catch {
    return path.resolve(process.cwd());
  }
})();

function globToRegExp(pattern: string): RegExp {
  let out = "^";
  for (let index = 0; index < pattern.length; index += 1) {
    const char = pattern[index];
    if (char === "*") {
      if (pattern[index + 1] === "*") {
        index += 1;
        if (pattern[index + 1] === "/") {
          index += 1;
          out += "(?:.*/)?";
        } else {
          out += ".*";
        }
      } else {
        out += "[^/]*";
      }
    } else if (char === "?") {
      out += "[^/]";
    } else if (char === "/") {
      out += "/";
    } else {
      out += char.replace(/[.+^${}()|[\]\\]/g, "\\$&");
    }
  }
  return new RegExp(`${out}$`);
}

const UNICODE_SPACES_RE = /[\u00A0\u2000-\u200B\u202F\u205F\u3000]/g;

function normalizePiToolPath(raw: string): string {
  let normalized = raw.replace(UNICODE_SPACES_RE, " ").trim();
  if (normalized.startsWith("@")) {
    normalized = normalized.slice(1).trim();
  }
  if (normalized.startsWith("file://")) {
    try {
      normalized = fileURLToPath(normalized);
    } catch {
      // Keep original string if malformed file:// URL so it stays safely blocked below.
    }
  }
  if (normalized === "~") {
    normalized = os.homedir();
  } else if (normalized.startsWith("~/") || normalized.startsWith("~\\")) {
    normalized = path.join(os.homedir(), normalized.slice(2));
  }
  return normalized;
}

function resolveRealTarget(raw: string): string {
  const expanded = normalizePiToolPath(raw);
  const lexical = path.resolve(workspaceRoot, expanded);
  return resolveRealPath(lexical);
}

function isInsideDir(candidate: string, directory: string): boolean {
  const rel = path.relative(directory, candidate);
  return rel === "" || (!rel.startsWith("..") && !path.isAbsolute(rel));
}

function hitsForbiddenAbsPath(raw: unknown): string | null {
  if (typeof raw !== "string" || raw.trim() === "" || forbiddenAbsPaths.length === 0) {
    return null;
  }
  const expanded = normalizePiToolPath(raw);
  const lexical = path.resolve(workspaceRoot, expanded);
  const real = resolveRealTarget(expanded);
  for (const masked of forbiddenAbsPaths) {
    if (isInsideDir(lexical, masked) || isInsideDir(real, masked)) {
      return masked;
    }
  }
  return null;
}

function relativeTarget(raw: unknown): string | null {
  if (typeof raw !== "string" || raw.trim() === "") {
    return null;
  }
  const expanded = normalizePiToolPath(raw);
  if (expanded === "") {
    return null;
  }
  const resolved = resolveRealTarget(expanded);
  const relative = path.relative(workspaceRoot, resolved);
  if (relative === "" || relative.startsWith("..") || path.isAbsolute(relative)) {
    return null;
  }
  return relative.split(path.sep).join("/");
}

function normalizePattern(raw: string): string {
  let pattern = raw.replace(/\\/g, "/");
  while (pattern.startsWith("./")) {
    pattern = pattern.slice(2);
  }
  return pattern.replace(/\/+$/, "");
}

function hasGlobChars(pattern: string): boolean {
  return pattern.includes("*") || pattern.includes("?") || pattern.includes("[");
}

function contains(relative: string, rawPattern: string): boolean {
  const pattern = normalizePattern(rawPattern);
  if (pattern === "" || pattern === ".") {
    return true;
  }
  if (hasGlobChars(pattern)) {
    return globToRegExp(pattern).test(relative);
  }
  return relative === pattern || relative.startsWith(`${pattern}/`);
}

function matches(relative: string, rawPattern: string): boolean {
  const pattern = normalizePattern(rawPattern);
  if (pattern === "" || pattern === ".") {
    return true;
  }
  if (hasGlobChars(pattern)) {
    return globToRegExp(pattern).test(relative);
  }
  return (
    relative === pattern ||
    relative.startsWith(`${pattern}/`) ||
    pattern.startsWith(`${relative}/`)
  );
}

const READ_TOOLS = new Set(["read", "grep", "find", "ls"]);

export default function (pi: ExtensionAPI) {
  pi.on("tool_call", async (event) => {
    const input = event.input as
      | { path?: string; file_path?: string; dir?: string; cwd?: string }
      | undefined;
    const rawPath = input?.path ?? input?.file_path ?? input?.dir ?? input?.cwd;

    if (READ_TOOLS.has(event.toolName) || event.toolName === "write" || event.toolName === "edit") {
      const masked = hitsForbiddenAbsPath(rawPath);
      if (masked !== null) {
        return {
          block: true,
          reason:
            "Olympus holdout guard: access to out-of-repo verification/holdout paths is forbidden for builders.",
        };
      }
    }

    if (event.toolName !== "write" && event.toolName !== "edit") {
      return;
    }
    const targetRaw = input?.path ?? input?.file_path;
    if (
      allowedAbsDirs.length > 0 &&
      typeof targetRaw === "string" &&
      normalizePiToolPath(targetRaw) !== ""
    ) {
      const realTarget = resolveRealTarget(targetRaw);
      if (allowedAbsDirs.some((absDir) => isInsideDir(realTarget, absDir))) {
        return;
      }
    }
    const relative = relativeTarget(targetRaw);
    if (relative === null) {
      return {
        block: true,
        reason: "Olympus scope guard: target path escapes the sandbox workspace (or traverses an escaping symlink).",
      };
    }
    const forbidden = forbiddenGlobs.find((pattern) => matches(relative, pattern));
    if (forbidden !== undefined) {
      return {
        block: true,
        reason: `Olympus scope guard: '${relative}' matches forbidden shared-contract glob '${forbidden}'.`,
      };
    }
    if (!strictScope) {
      return;
    }
    if (!relWriteScope.some((pattern) => contains(relative, pattern))) {
      return {
        block: true,
        reason: `Olympus scope guard: '${relative}' is outside write_scope ${JSON.stringify(writeScope)}.`,
      };
    }
  });
}

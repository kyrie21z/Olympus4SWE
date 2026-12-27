export interface KeyboardTargetLike {
  readonly tagName?: string;
  readonly isContentEditable?: boolean;
  getAttribute?(name: string): string | null;
  closest?(selector: string): unknown;
}

export interface KeyboardEventLike {
  readonly key: string;
  readonly ctrlKey?: boolean;
  readonly metaKey?: boolean;
  readonly altKey?: boolean;
  readonly shiftKey?: boolean;
  readonly isComposing?: boolean;
  readonly defaultPrevented?: boolean;
  readonly target?: EventTarget | KeyboardTargetLike | null;
}

export type EventNavDirection = "next" | "prev";

export interface EventNavOutcome {
  readonly page: number;
  readonly indexInPage: number;
}

const EDITABLE_TAGS = new Set(["INPUT", "TEXTAREA", "SELECT"]);
const EDITABLE_ROLES = new Set(["textbox", "searchbox", "combobox", "spinbutton"]);

export function isEditableKeyboardTarget(
  target: EventTarget | KeyboardTargetLike | null | undefined,
): boolean {
  if (!target || typeof target !== "object") return false;
  const el = target as KeyboardTargetLike;
  if (el.isContentEditable) return true;
  const tag = typeof el.tagName === "string" ? el.tagName.toUpperCase() : "";
  if (EDITABLE_TAGS.has(tag)) return true;
  const role = el.getAttribute?.("role")?.toLowerCase() ?? "";
  if (EDITABLE_ROLES.has(role)) return true;
  if (typeof el.closest === "function") {
    if (el.closest('input, textarea, select, [contenteditable=""], [contenteditable="true"], [role="textbox"], [role="combobox"]')) {
      return true;
    }
  }
  return false;
}

export function resolveEventNavDirection(event: KeyboardEventLike): EventNavDirection | null {
  if (event.defaultPrevented || event.isComposing) return null;
  if (event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return null;
  if (isEditableKeyboardTarget(event.target)) return null;

  if (event.key === "j" || event.key === "ArrowDown") return "next";
  if (event.key === "k" || event.key === "ArrowUp") return "prev";
  return null;
}

/**
 * Compute next selected item index and page for Linear/GitHub-style j/k list navigation.
 * Returns null when the list is empty or already at the boundary.
 */
export function resolveEventNavStep(params: {
  direction: EventNavDirection;
  currentIndex: number;
  pageItemCount: number;
  currentPage: number;
  totalPages: number;
  pageSize: number;
  totalItems: number;
}): EventNavOutcome | null {
  const { direction, currentIndex, pageItemCount, currentPage, totalPages, pageSize, totalItems } =
    params;
  if (totalItems <= 0 || pageItemCount <= 0 || totalPages <= 0) return null;

  if (direction === "next") {
    if (currentIndex < 0) {
      return { page: currentPage, indexInPage: 0 };
    }
    if (currentIndex + 1 < pageItemCount) {
      return { page: currentPage, indexInPage: currentIndex + 1 };
    }
    if (currentPage + 1 < totalPages) {
      return { page: currentPage + 1, indexInPage: 0 };
    }
    return null;
  }

  // direction === "prev"
  if (currentIndex < 0) {
    return { page: currentPage, indexInPage: pageItemCount - 1 };
  }
  if (currentIndex > 0) {
    return { page: currentPage, indexInPage: currentIndex - 1 };
  }
  if (currentPage > 0) {
    const prevPage = currentPage - 1;
    const prevPageCount = Math.min(pageSize, totalItems - prevPage * pageSize);
    return { page: prevPage, indexInPage: Math.max(0, prevPageCount - 1) };
  }
  return null;
}

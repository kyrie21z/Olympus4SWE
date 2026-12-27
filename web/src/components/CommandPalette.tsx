/*
 * Global Command Palette (Ctrl/⌘+K) — Linear / T3 Code style instant keyboard launcher.
 * Zero open/close animation for high-frequency keyboard ergonomics; IME-safe.
 */
import { CornerDownLeft, Search, X } from "lucide-react";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";

import { useT } from "../i18n";
import { cn } from "../lib/cn";
import {
  filterAndRankCommands,
  firstEnabledIndex,
  groupCommandsByCategory,
  isImeComposingEvent,
  moveSelectionIndex,
  type CommandCategory,
  type CommandEntry,
} from "../lib/commandPalette";
import { Kbd, KbdGroup } from "./ui/kbd";

export interface CommandPaletteAction extends CommandEntry {
  icon?: ReactNode;
  onSelect: () => void;
}

export interface CommandPaletteProps {
  open: boolean;
  onClose: () => void;
  commands: readonly CommandPaletteAction[];
}

const CATEGORY_LABEL_KEY: Record<CommandCategory, string> = {
  navigation: "页面跳转",
  actions: "快捷操作",
  projects: "项目",
  chapters: "历史章节",
  slash: "斜杠命令",
};

interface DisplaySection {
  key: string;
  label: string;
  items: CommandPaletteAction[];
}

export function CommandPalette({ open, onClose, commands }: CommandPaletteProps) {
  const t = useT();
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);

  const inputRef = useRef<HTMLInputElement | null>(null);
  const itemRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const composingRef = useRef(false);
  const previousFocusRef = useRef<HTMLElement | null>(null);

  const hasQuery = query.trim().length > 0;

  const filtered = useMemo(
    () => filterAndRankCommands(commands, query),
    [commands, query],
  );

  const sections = useMemo<DisplaySection[]>(() => {
    if (filtered.length === 0) return [];
    if (hasQuery) {
      return [
        {
          key: "matches",
          label: t("匹配结果"),
          items: filtered,
        },
      ];
    }
    return groupCommandsByCategory(filtered).map((group) => ({
      key: group.category,
      label: t(CATEGORY_LABEL_KEY[group.category]),
      items: group.items,
    }));
  }, [filtered, hasQuery, t]);

  const flatItems = useMemo(
    () => sections.flatMap((section) => section.items),
    [sections],
  );

  const safeActiveIndex = useMemo(() => {
    if (flatItems.length === 0) return -1;
    if (
      activeIndex >= 0 &&
      activeIndex < flatItems.length &&
      !flatItems[activeIndex].disabled
    ) {
      return activeIndex;
    }
    return firstEnabledIndex(flatItems);
  }, [activeIndex, flatItems]);

  const closeAndRestoreFocus = useCallback(() => {
    const prev = previousFocusRef.current;
    previousFocusRef.current = null;
    onClose();
    if (prev && prev.isConnected) {
      window.requestAnimationFrame(() => prev.focus());
    }
  }, [onClose]);

  const executeItem = useCallback(
    (item: CommandPaletteAction) => {
      if (item.disabled) return;
      previousFocusRef.current = null;
      onClose();
      item.onSelect();
    },
    [onClose],
  );

  useEffect(() => {
    if (!open) {
      const prev = previousFocusRef.current;
      previousFocusRef.current = null;
      if (prev && prev.isConnected) {
        window.requestAnimationFrame(() => prev.focus());
      }
      return;
    }
    previousFocusRef.current =
      document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setQuery("");
    setActiveIndex(0);
    composingRef.current = false;
    const frame = window.requestAnimationFrame(() => {
      inputRef.current?.focus();
    });
    return () => window.cancelAnimationFrame(frame);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    setActiveIndex(firstEnabledIndex(flatItems));
  }, [query, open, flatItems.length]);

  useEffect(() => {
    if (!open || safeActiveIndex < 0) return;
    const el = itemRefs.current[safeActiveIndex];
    el?.scrollIntoView({ block: "nearest" });
  }, [open, safeActiveIndex]);

  useEffect(() => {
    if (!open) return;
    const onGlobalKeyDown = (event: KeyboardEvent) => {
      if (isImeComposingEvent(event) || composingRef.current) return;
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        closeAndRestoreFocus();
      }
    };
    window.addEventListener("keydown", onGlobalKeyDown, true);
    return () => window.removeEventListener("keydown", onGlobalKeyDown, true);
  }, [open, closeAndRestoreFocus]);

  if (!open) return null;

  const handleInputKeyDown = (event: ReactKeyboardEvent<HTMLInputElement>) => {
    if (composingRef.current || isImeComposingEvent(event.nativeEvent)) {
      return;
    }

    if (event.key === "ArrowDown") {
      event.preventDefault();
      setActiveIndex((prev) => moveSelectionIndex(flatItems, prev, "next"));
      return;
    }

    if (event.key === "ArrowUp") {
      event.preventDefault();
      setActiveIndex((prev) => moveSelectionIndex(flatItems, prev, "prev"));
      return;
    }

    if (event.key === "Home") {
      event.preventDefault();
      setActiveIndex(firstEnabledIndex(flatItems));
      return;
    }

    if (event.key === "End") {
      event.preventDefault();
      for (let i = flatItems.length - 1; i >= 0; i -= 1) {
        if (!flatItems[i].disabled) {
          setActiveIndex(i);
          break;
        }
      }
      return;
    }

    if (event.key === "Enter") {
      event.preventDefault();
      if (safeActiveIndex >= 0 && safeActiveIndex < flatItems.length) {
        executeItem(flatItems[safeActiveIndex]);
      }
      return;
    }

    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      closeAndRestoreFocus();
    }
  };

  let runningFlatIndex = 0;
  const activeDescendantId =
    safeActiveIndex >= 0 && flatItems[safeActiveIndex]
      ? `command-palette-option-${flatItems[safeActiveIndex].id}`
      : undefined;

  return createPortal(
    <div
      id="command-palette-backdrop"
      className="fixed inset-0 z-50 flex items-start justify-center bg-background/65 px-4 pt-[11vh] backdrop-blur-[2px]"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) {
          closeAndRestoreFocus();
        }
      }}
    >
      <div
        id="command-palette"
        role="dialog"
        aria-modal="true"
        aria-label={t("全局命令面板")}
        className="flex w-full max-w-[560px] flex-col overflow-hidden rounded-xl border border-border bg-popover text-popover-foreground shadow-lg"
      >
        <div className="flex items-center gap-2.5 border-b border-border/80 px-3.5 py-2.5">
          <Search className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
          <input
            ref={inputRef}
            id="command-palette-input"
            type="text"
            role="combobox"
            aria-expanded="true"
            aria-controls="command-palette-list"
            aria-autocomplete="list"
            aria-activedescendant={activeDescendantId}
            autoComplete="off"
            spellCheck={false}
            value={query}
            placeholder={t("搜索页面、项目、历史章节、命令或设置…")}
            className="h-7 min-w-0 flex-1 bg-transparent text-sm text-foreground placeholder:text-muted-foreground/75 outline-none"
            onChange={(event) => setQuery(event.currentTarget.value)}
            onCompositionStart={() => {
              composingRef.current = true;
            }}
            onCompositionEnd={() => {
              composingRef.current = false;
            }}
            onKeyDown={handleInputKeyDown}
          />
          {hasQuery && (
            <button
              type="button"
              id="command-palette-clear"
              aria-label={t("清除搜索")}
              title={t("清除搜索")}
              className="inline-flex size-6 shrink-0 cursor-pointer items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
              onClick={() => {
                setQuery("");
                inputRef.current?.focus();
              }}
            >
              <X className="size-3.5" />
            </button>
          )}
          <Kbd variant="outline">Esc</Kbd>
        </div>

        <div
          id="command-palette-list"
          role="listbox"
          aria-label={t("命令列表")}
          className="max-h-[min(56vh,420px)] overflow-y-auto p-1.5"
        >
          {sections.length === 0 ? (
            <div
              id="command-palette-empty"
              className="flex flex-col items-center justify-center gap-1.5 px-4 py-10 text-center"
            >
              <p className="text-sm font-medium text-foreground">
                {t("未找到匹配「{query}」的命令", { query: query.trim() })}
              </p>
              <p className="text-xs text-muted-foreground">
                {t("尝试输入项目名、章节标题、Runs、Nyx、主题或语言关键词")}
              </p>
            </div>
          ) : (
            sections.map((section) => (
              <div key={section.key} className="mb-1.5 last:mb-0">
                <div className="px-2.5 pb-1 pt-1.5 text-3xs font-semibold uppercase tracking-wider text-muted-foreground">
                  {section.label}
                </div>
                <div className="flex flex-col gap-0.5">
                  {section.items.map((item) => {
                    const currentIdx = runningFlatIndex;
                    runningFlatIndex += 1;
                    const isSelected = currentIdx === safeActiveIndex;
                    return (
                      <button
                        key={item.id}
                        ref={(el) => {
                          itemRefs.current[currentIdx] = el;
                        }}
                        id={`command-palette-option-${item.id}`}
                        type="button"
                        role="option"
                        aria-selected={isSelected}
                        disabled={item.disabled}
                        data-command-id={item.id}
                        data-command-category={item.category}
                        data-selected={isSelected ? "true" : "false"}
                        className={cn(
                          "flex w-full cursor-pointer items-center justify-between gap-3 rounded-lg px-2.5 py-2 text-left text-xs transition-colors",
                          isSelected
                            ? "bg-accent text-accent-foreground"
                            : "text-popover-foreground hover:bg-accent/60",
                          item.disabled && "cursor-not-allowed opacity-45",
                        )}
                        onMouseMove={() => {
                          if (!item.disabled && safeActiveIndex !== currentIdx) {
                            setActiveIndex(currentIdx);
                          }
                        }}
                        onClick={() => executeItem(item)}
                      >
                        <span className="flex min-w-0 flex-1 items-center gap-2.5">
                          <span
                            className={cn(
                              "inline-flex size-6 shrink-0 items-center justify-center rounded-md border",
                              isSelected
                                ? "border-border bg-card text-primary"
                                : "border-border/60 bg-muted/40 text-muted-foreground",
                            )}
                            aria-hidden="true"
                          >
                            {item.icon}
                          </span>
                          <span className="flex min-w-0 flex-1 flex-col">
                            <span className="flex items-center gap-1.5 truncate font-medium">
                              <span className="truncate">{item.title}</span>
                              {item.active && (
                                <span className="shrink-0 rounded bg-primary/15 px-1.5 py-0.5 font-mono text-3xs text-primary">
                                  {t("当前")}
                                </span>
                              )}
                            </span>
                            {item.subtitle && (
                              <span className="truncate text-2xs text-muted-foreground">
                                {item.subtitle}
                              </span>
                            )}
                          </span>
                        </span>

                        <span className="flex shrink-0 items-center gap-1.5">
                          {item.badge && (
                            <span className="rounded bg-muted px-1.5 py-0.5 font-mono text-3xs text-muted-foreground">
                              {item.badge}
                            </span>
                          )}
                          {item.shortcut && item.shortcut.length > 0 ? (
                            <KbdGroup>
                              {item.shortcut.map((keyLabel) => (
                                <Kbd key={keyLabel} variant="outline">
                                  {keyLabel}
                                </Kbd>
                              ))}
                            </KbdGroup>
                          ) : isSelected ? (
                            <CornerDownLeft
                              className="size-3.5 text-muted-foreground"
                              aria-hidden="true"
                            />
                          ) : null}
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>
            ))
          )}
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/80 bg-muted/35 px-3.5 py-2 text-2xs text-muted-foreground">
          <div className="flex items-center gap-3">
            <span className="inline-flex items-center gap-1">
              <KbdGroup>
                <Kbd variant="outline">↑</Kbd>
                <Kbd variant="outline">↓</Kbd>
              </KbdGroup>
              <span>{t("移动")}</span>
            </span>
            <span className="inline-flex items-center gap-1">
              <Kbd variant="outline">↵</Kbd>
              <span>{t("执行命令")}</span>
            </span>
            <span className="inline-flex items-center gap-1">
              <Kbd variant="outline">Esc</Kbd>
              <span>{t("关闭")}</span>
            </span>
          </div>
          <span className="font-mono text-3xs tabular-nums">
            {t("{count} 项可用", { count: flatItems.length })}
          </span>
        </div>
      </div>
    </div>,
    document.body,
  );
}

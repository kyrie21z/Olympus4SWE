/*
 * Keyboard Shortcuts Reference Dialog (?) — displays only live, verified shortcuts
 * and dynamically reflects the active Send Shortcut preference from Settings.
 */
import { Keyboard, Settings, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef } from "react";
import { createPortal } from "react-dom";

import { useT } from "../i18n";
import { buildShortcutGroups, isImeComposingEvent } from "../lib/commandPalette";
import { isMacPlatform, useSendShortcut } from "../state/preferences";
import { Button } from "./ui/button";
import { Kbd, KbdGroup } from "./ui/kbd";

export interface ShortcutsDialogProps {
  open: boolean;
  onClose: () => void;
  onOpenSettings?: () => void;
}

export function ShortcutsDialog({
  open,
  onClose,
  onOpenSettings,
}: ShortcutsDialogProps) {
  const t = useT();
  const sendShortcut = useSendShortcut();
  const isMac = useMemo(() => isMacPlatform(), []);
  const groups = useMemo(
    () => buildShortcutGroups(sendShortcut, isMac),
    [sendShortcut, isMac],
  );

  const closeBtnRef = useRef<HTMLButtonElement | null>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);

  const closeAndRestoreFocus = useCallback(() => {
    const prev = previousFocusRef.current;
    previousFocusRef.current = null;
    onClose();
    if (prev && prev.isConnected) {
      window.requestAnimationFrame(() => prev.focus());
    }
  }, [onClose]);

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
    const frame = window.requestAnimationFrame(() => {
      closeBtnRef.current?.focus();
    });
    return () => window.cancelAnimationFrame(frame);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onGlobalKeyDown = (event: KeyboardEvent) => {
      if (isImeComposingEvent(event)) return;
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

  return createPortal(
    <div
      id="shortcuts-dialog-backdrop"
      className="fixed inset-0 z-50 flex items-center justify-center bg-background/65 px-4 py-8 backdrop-blur-[2px]"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) {
          closeAndRestoreFocus();
        }
      }}
    >
      <div
        id="shortcuts-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="shortcuts-dialog-title"
        className="flex max-h-[85vh] w-full max-w-[540px] flex-col overflow-hidden rounded-xl border border-border bg-popover text-popover-foreground shadow-lg"
      >
        <div className="flex items-center justify-between gap-3 border-b border-border/80 px-4 py-3">
          <div className="flex min-w-0 items-center gap-2.5">
            <span className="inline-flex size-7 shrink-0 items-center justify-center rounded-lg border border-border bg-card text-primary">
              <Keyboard className="size-4" aria-hidden="true" />
            </span>
            <div className="min-w-0">
              <h2
                id="shortcuts-dialog-title"
                className="font-display text-sm font-medium tracking-tight text-foreground"
              >
                {t("快捷键速查表")}
              </h2>
              <p className="truncate text-2xs text-muted-foreground">
                {sendShortcut === "enter"
                  ? t("当前发送键偏好：Enter 发送 · Shift+Enter 换行")
                  : t("当前发送键偏好：Ctrl/⌘+Enter 发送 · Enter 换行")}
              </p>
            </div>
          </div>

          <button
            ref={closeBtnRef}
            type="button"
            id="shortcuts-dialog-close"
            aria-label={t("关闭")}
            title={t("关闭")}
            onClick={closeAndRestoreFocus}
            className="inline-flex size-7 shrink-0 cursor-pointer items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
          >
            <X className="size-4" />
          </button>
        </div>

        <div className="flex flex-col gap-4 overflow-y-auto px-4 py-3.5">
          {groups.map((group) => (
            <section
              key={group.id}
              data-shortcut-group={group.id}
              className="flex flex-col gap-1.5"
            >
              <h3 className="px-1 text-3xs font-semibold uppercase tracking-wider text-muted-foreground">
                {t(group.titleKey)}
              </h3>
              <div className="divide-y divide-border/50 overflow-hidden rounded-lg border border-border/70 bg-card/70">
                {group.items.map((item) => (
                  <div
                    key={item.id}
                    data-shortcut-id={item.id}
                    className="flex items-center justify-between gap-3 px-3 py-2 text-xs"
                  >
                    <div className="min-w-0 flex-1">
                      <div className="text-foreground">{t(item.labelKey)}</div>
                      {item.detailKey && (
                        <div className="mt-0.5 text-2xs text-muted-foreground">
                          {t(item.detailKey)}
                        </div>
                      )}
                    </div>
                    <KbdGroup className="shrink-0">
                      {item.keys.map((keyLabel) => (
                        <Kbd key={keyLabel} variant="outline" className="h-5 min-w-5 px-1.5">
                          {keyLabel}
                        </Kbd>
                      ))}
                    </KbdGroup>
                  </div>
                ))}
              </div>
            </section>
          ))}
        </div>

        <div className="flex items-center justify-between gap-2 border-t border-border/80 bg-muted/35 px-4 py-2 text-2xs text-muted-foreground">
          <span className="truncate">{t("IME 组合态自动暂停拦截")}</span>
          <div className="flex shrink-0 items-center gap-2">
            {onOpenSettings && (
              <Button
                type="button"
                id="shortcuts-open-settings"
                variant="ghost"
                size="compact"
                className="gap-1.5 text-xs text-muted-foreground hover:text-foreground"
                onClick={() => {
                  previousFocusRef.current = null;
                  onClose();
                  onOpenSettings();
                }}
              >
                <Settings className="size-3.5 text-primary/85" />
                <span>{t("修改发送键偏好")}</span>
              </Button>
            )}
            <Kbd variant="outline">Esc</Kbd>
          </div>
        </div>
      </div>
    </div>,
    document.body,
  );
}

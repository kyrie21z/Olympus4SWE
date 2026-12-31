/*
 * Adapted from pingdotgg/t3code (MIT License, Copyright (c) 2026 T3 Tools Inc.)
 * apps/web/src/components/ui/sheet.tsx
 */
import { Dialog as SheetPrimitive } from "@base-ui/react/dialog";
import type * as React from "react";

import { cn } from "../../lib/cn";

export const Sheet = SheetPrimitive.Root;
export const SheetTrigger = SheetPrimitive.Trigger;
export const SheetClose = SheetPrimitive.Close;

export function SheetBackdrop({ className, ...props }: SheetPrimitive.Backdrop.Props) {
  return (
    <SheetPrimitive.Backdrop
      className={cn(
        "fixed inset-0 z-[var(--z-sheet)] bg-[var(--backdrop-scrim)] backdrop-blur-[2px] transition-opacity duration-200 ease-[var(--ease-drawer)] motion-reduce:transition-none data-ending-style:opacity-0 data-starting-style:opacity-0",
        className,
      )}
      data-slot="sheet-backdrop"
      {...props}
    />
  );
}

export function SheetPopup({
  className,
  children,
  side = "right",
  ...props
}: SheetPrimitive.Popup.Props & {
  side?: "right" | "left";
}) {
  return (
    <SheetPrimitive.Portal>
      <SheetBackdrop />
      <SheetPrimitive.Viewport
        className={cn(
          "fixed inset-0 z-[var(--z-sheet)] flex",
          side === "right" ? "justify-end" : "justify-start",
        )}
        data-slot="sheet-viewport"
      >
        <SheetPrimitive.Popup
          className={cn(
            "relative flex h-full w-full flex-col bg-card text-card-foreground shadow-sheet outline-none transition-transform duration-200 ease-[var(--ease-drawer)] motion-reduce:transition-none",
            side === "right"
              ? "max-w-[540px] border-l border-border data-ending-style:translate-x-8 data-starting-style:translate-x-8"
              : "max-w-[300px] border-r border-border data-ending-style:-translate-x-8 data-starting-style:-translate-x-8",
            className,
          )}
          data-slot="sheet-popup"
          {...props}
        >
          {children}
        </SheetPrimitive.Popup>
      </SheetPrimitive.Viewport>
    </SheetPrimitive.Portal>
  );
}

export function SheetTitle({ className, ...props }: SheetPrimitive.Title.Props) {
  return (
    <SheetPrimitive.Title
      className={cn("font-medium text-sm tracking-tight text-balance text-foreground", className)}
      data-slot="sheet-title"
      {...props}
    />
  );
}

export function SheetHeader({ className, ...props }: React.ComponentProps<"header">) {
  return (
    <header
      className={cn(
        "flex items-center justify-between gap-3 border-b border-border px-4 py-3",
        className,
      )}
      data-slot="sheet-header"
      {...props}
    />
  );
}

export function SheetFooter({ className, ...props }: React.ComponentProps<"footer">) {
  return (
    <footer
      className={cn(
        "flex items-center justify-end gap-2 border-t border-border bg-card px-4 py-3",
        className,
      )}
      data-slot="sheet-footer"
      {...props}
    />
  );
}

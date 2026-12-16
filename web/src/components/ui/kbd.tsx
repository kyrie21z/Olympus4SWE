/*
 * Adapted from pingdotgg/t3code (MIT License, Copyright (c) 2026 T3 Tools Inc.)
 * apps/web/src/components/ui/kbd.tsx
 */
import type * as React from "react";

import { cn } from "../../lib/cn";

export function Kbd({
  className,
  variant = "default",
  ...props
}: React.ComponentProps<"kbd"> & {
  variant?: "default" | "outline";
}) {
  return (
    <kbd
      className={cn(
        "pointer-events-none inline-flex h-4.5 min-w-4.5 select-none items-center justify-center gap-0.5 rounded px-1 font-sans font-medium text-2xs leading-none text-muted-foreground",
        variant === "outline"
          ? "border border-border bg-card shadow-2xs"
          : "bg-foreground/[0.06] dark:bg-foreground/[0.09]",
        className,
      )}
      data-slot="kbd"
      {...props}
    />
  );
}

export function KbdGroup({ className, ...props }: React.ComponentProps<"kbd">) {
  return (
    <kbd
      className={cn("inline-flex items-center gap-1", className)}
      data-slot="kbd-group"
      {...props}
    />
  );
}

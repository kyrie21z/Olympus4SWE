import type * as React from "react";

import { cn } from "../../lib/cn";

export interface SkeletonProps extends React.ComponentProps<"div"> {}

/**
 * Low-contrast loading placeholder aligned with Ariadne warm-stone / obsidian tokens.
 * Respects prefers-reduced-motion automatically.
 */
export function Skeleton({ className, ...props }: SkeletonProps) {
  return (
    <div
      data-slot="skeleton"
      aria-hidden="true"
      className={cn(
        "rounded-md bg-muted/85 ring-1 ring-inset ring-border/40 animate-[pulse_2.2s_ease-in-out_infinite] motion-reduce:animate-none",
        className,
      )}
      {...props}
    />
  );
}

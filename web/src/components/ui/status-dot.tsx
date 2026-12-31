/*
 * Optical status indicator dot adapted from pingdotgg/t3code (MIT License, Copyright (c) 2026 T3 Tools Inc.)
 */
import { cva, type VariantProps } from "class-variance-authority";

import { cn } from "../../lib/cn";

const statusDotVariants = cva("inline-block size-2 shrink-0 rounded-full", {
  defaultVariants: {
    tone: "muted",
  },
  variants: {
    tone: {
      ok: "bg-success",
      live: "bg-info",
      warn: "bg-warning",
      bad: "bg-error",
      muted: "bg-muted-foreground/50",
    },
    pulse: {
      true: "animate-status-pulse motion-reduce:animate-none",
      false: "",
    },
  },
});

export function StatusDot({
  tone = "muted",
  pulse = false,
  className,
}: VariantProps<typeof statusDotVariants> & { className?: string }) {
  return (
    <span
      aria-hidden="true"
      className={cn(statusDotVariants({ tone, pulse }), className)}
      data-tone={tone ?? "muted"}
    />
  );
}

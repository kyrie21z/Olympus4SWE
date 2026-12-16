/*
 * Adapted from pingdotgg/t3code (MIT License, Copyright (c) 2026 T3 Tools Inc.)
 * apps/web/src/components/ui/badge.tsx
 */
import { mergeProps } from "@base-ui/react/merge-props";
import { useRender } from "@base-ui/react/use-render";
import { cva, type VariantProps } from "class-variance-authority";

import { cn } from "../../lib/cn";

const badgeVariants = cva(
  "relative inline-flex shrink-0 items-center justify-center gap-1 whitespace-nowrap rounded-md border border-transparent font-medium tabular-nums outline-none transition-colors [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-3",
  {
    defaultVariants: {
      size: "default",
      variant: "secondary",
    },
    variants: {
      size: {
        sm: "h-4.5 min-w-4.5 rounded px-1.5 text-2xs leading-none",
        default: "h-5 min-w-5 px-1.5 text-xs leading-none",
        lg: "h-6 min-w-6 px-2 text-xs leading-none",
        pill: "h-5.5 min-w-5.5 rounded-full px-2 text-xs leading-none",
      },
      variant: {
        default: "bg-primary text-primary-foreground",
        secondary: "bg-secondary text-secondary-foreground",
        outline: "border-border bg-card text-foreground",
        muted: "bg-muted text-muted-foreground",
        success: "bg-success-surface text-success-foreground border-success/20",
        warning: "bg-warning-surface text-warning-foreground border-warning/25",
        error: "bg-error-surface text-error-foreground border-error/25",
        info: "bg-info-surface text-info-foreground border-info/20",
      },
    },
  },
);

export interface UiBadgeProps
  extends useRender.ComponentProps<"span">,
    VariantProps<typeof badgeVariants> {}

export function UiBadge({ className, variant, size, render, ...props }: UiBadgeProps) {
  const defaultProps = {
    className: cn(badgeVariants({ className, size, variant })),
    "data-slot": "badge",
  };

  return useRender({
    defaultTagName: "span",
    props: mergeProps<"span">(defaultProps, props),
    render,
  });
}

export { badgeVariants };

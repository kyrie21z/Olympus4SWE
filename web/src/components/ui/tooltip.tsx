/*
 * Adapted from pingdotgg/t3code (MIT License, Copyright (c) 2026 T3 Tools Inc.)
 * apps/web/src/components/ui/tooltip.tsx
 */
import { Tooltip as TooltipPrimitive } from "@base-ui/react/tooltip";

import { cn } from "../../lib/cn";

export const TooltipProvider = TooltipPrimitive.Provider;
export const Tooltip = TooltipPrimitive.Root;
export const TooltipTrigger = TooltipPrimitive.Trigger;

export function TooltipPopup({
  className,
  side = "bottom",
  sideOffset = 6,
  children,
  ...props
}: TooltipPrimitive.Popup.Props & {
  side?: TooltipPrimitive.Positioner.Props["side"];
  sideOffset?: TooltipPrimitive.Positioner.Props["sideOffset"];
}) {
  return (
    <TooltipPrimitive.Portal>
      <TooltipPrimitive.Positioner
        className="z-[var(--z-popover)]"
        side={side}
        sideOffset={sideOffset}
      >
        <TooltipPrimitive.Popup
          className={cn(
            "origin-(--transform-origin) rounded-md border border-border bg-popover px-2 py-1 text-xs font-medium text-popover-foreground shadow-popover transition-[scale,opacity] duration-150 ease-[var(--ease-out)] motion-reduce:transition-none motion-safe:data-ending-style:scale-95 data-ending-style:opacity-0 motion-safe:data-starting-style:scale-95 data-starting-style:opacity-0",
            className,
          )}
          data-slot="tooltip-popup"
          {...props}
        >
          {children}
        </TooltipPrimitive.Popup>
      </TooltipPrimitive.Positioner>
    </TooltipPrimitive.Portal>
  );
}

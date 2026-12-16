/*
 * Native Olympus4SWE Brand Vector Emblem (OlympusMark)
 * Restored from canonical diamond-peak favicon geometry (commit 4b79243)
 * and bound strictly to CSS design tokens in tokens.css.
 */
import type { SVGProps } from "react";

export interface OlympusMarkProps extends Omit<SVGProps<SVGSVGElement>, "width" | "height"> {
  size?: number;
}

export function OlympusMark({ size = 20, className, ...props }: OlympusMarkProps) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 24 24"
      width={size}
      height={size}
      fill="none"
      aria-hidden="true"
      className={className}
      data-slot="olympus-mark"
      {...props}
    >
      <path
        d="M12 2L22 12L12 22L2 12Z"
        fill="var(--brand-frame-fill)"
        fillOpacity="0.86"
        stroke="var(--brand-frame-stroke)"
        strokeWidth="1.65"
        strokeLinejoin="miter"
      />
      <path
        d="M7.5 14.25L12 7.75L16.5 14.25"
        stroke="var(--brand-peak-stroke)"
        strokeWidth="1.75"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <path
        d="M9 16.5H15"
        stroke="var(--brand-base-stroke)"
        strokeOpacity="0.9"
        strokeWidth="1.5"
        strokeLinecap="round"
      />
      <path
        d="M12 11.2L13.45 12.65L12 14.1L10.55 12.65Z"
        fill="var(--brand-core-fill)"
      />
    </svg>
  );
}

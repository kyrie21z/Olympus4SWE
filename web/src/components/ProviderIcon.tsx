/*
 * Self-contained geometric SVG brand marks for Olympus4SWE providers & external drivers.
 * Uses currentColor only (zero raw color literals, zero external assets) for light/dark parity.
 */
import type * as React from "react";

import { cn } from "../lib/cn";

export interface ProviderIconProps {
  providerId?: string | null;
  className?: string;
}

function normalizeProviderId(id?: string | null): string {
  const raw = (id ?? "").trim().toLowerCase();
  if (!raw || raw === "auto") return "auto";
  if (raw.includes("antigravity") || raw === "agy") return "antigravity";
  if (raw === "pi" || raw.startsWith("pi-") || raw.startsWith("pi:")) return "pi";
  if (raw.includes("opencode")) return "opencode";
  if (raw.includes("codebuddy")) return "codebuddy";
  if (raw.includes("zcode")) return "zcode";
  if (raw.includes("codex")) return "codex";
  if (raw.includes("openai")) return "openai";
  if (raw.includes("anthropic") || raw.includes("claude")) return "anthropic";
  if (raw.includes("bailian") || raw.includes("dashscope") || raw.includes("qwen")) return "bailian";
  if (raw.includes("qoder")) return "qoder";
  return raw;
}

export function ProviderIcon({ providerId, className }: ProviderIconProps) {
  const kind = normalizeProviderId(providerId);
  const shared: React.SVGProps<SVGSVGElement> = {
    viewBox: "0 0 16 16",
    fill: "none",
    "aria-hidden": true,
    className: cn("size-4 shrink-0", className),
  };

  switch (kind) {
    case "auto":
      return (
        <svg {...shared}>
          <path
            d="M8 1.75L9.55 6.45L14.25 8L9.55 9.55L8 14.25L6.45 9.55L1.75 8L6.45 6.45L8 1.75Z"
            stroke="currentColor"
            strokeWidth="1.35"
            strokeLinejoin="round"
          />
          <circle cx="8" cy="8" r="1.15" fill="currentColor" />
        </svg>
      );

    case "antigravity":
      return (
        <svg {...shared}>
          <path
            d="M3.25 13.1C4.7 8.4 6.35 3.1 8 3.1C9.65 3.1 11.3 8.4 12.75 13.1"
            stroke="currentColor"
            strokeWidth="1.55"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
          <path
            d="M4.85 9.65C6.8 8.3 9.2 8.3 11.15 9.65"
            stroke="currentColor"
            strokeWidth="1.35"
            strokeLinecap="round"
          />
          <circle cx="8" cy="5.65" r="0.95" fill="currentColor" />
        </svg>
      );

    case "pi":
      return (
        <svg {...shared}>
          <path
            d="M2.6 4.75H13.4"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinecap="round"
          />
          <path
            d="M5.7 4.75V10.9C5.7 12.05 5.15 12.8 4.25 13.15"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinecap="round"
          />
          <path
            d="M10.1 4.75V11.25C10.1 12.35 10.75 12.95 11.75 12.95C12.25 12.95 12.65 12.75 12.95 12.45"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinecap="round"
          />
        </svg>
      );

    case "opencode":
      return (
        <svg {...shared}>
          <rect
            x="2.25"
            y="2.75"
            width="11.5"
            height="10.5"
            rx="2.25"
            stroke="currentColor"
            strokeWidth="1.4"
          />
          <path
            d="M5.25 6.1L7.35 8L5.25 9.9"
            stroke="currentColor"
            strokeWidth="1.4"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
          <path
            d="M8.75 9.9H11.1"
            stroke="currentColor"
            strokeWidth="1.4"
            strokeLinecap="round"
          />
        </svg>
      );

    case "codebuddy":
      return (
        <svg {...shared}>
          <path
            d="M5.2 4.35L2.35 8L5.2 11.65"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
          <path
            d="M10.8 4.35L13.65 8L10.8 11.65"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
          <circle cx="8" cy="8" r="1.55" fill="currentColor" />
        </svg>
      );

    case "zcode":
      return (
        <svg {...shared}>
          <path
            d="M3.4 3.6H12.6L4.1 12.4H12.6"
            stroke="currentColor"
            strokeWidth="1.6"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      );

    case "codex":
      return (
        <svg {...shared}>
          <path
            d="M8 2.1L12.95 4.95V11.05L8 13.9L3.05 11.05V4.95L8 2.1Z"
            stroke="currentColor"
            strokeWidth="1.4"
            strokeLinejoin="round"
          />
          <path
            d="M6.4 6.35L9.9 8L6.4 9.65"
            stroke="currentColor"
            strokeWidth="1.35"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      );

    case "openai":
      return (
        <svg {...shared}>
          <circle cx="8" cy="8" r="5.3" stroke="currentColor" strokeWidth="1.35" />
          <path
            d="M8 2.7V8L12.55 10.65M8 8L3.45 10.65"
            stroke="currentColor"
            strokeWidth="1.3"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
          <circle cx="8" cy="8" r="1.45" fill="currentColor" />
        </svg>
      );

    case "anthropic":
      return (
        <svg {...shared}>
          <path
            d="M3.15 12.8L6.5 3.2H8.15L11.5 12.8"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
          <path
            d="M4.85 9.65H9.8"
            stroke="currentColor"
            strokeWidth="1.35"
            strokeLinecap="round"
          />
          <path
            d="M10.45 3.2L13.35 12.8"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinecap="round"
          />
        </svg>
      );

    case "bailian":
      return (
        <svg {...shared}>
          <path
            d="M8 2.15L13.35 5.45L8 8.75L2.65 5.45L8 2.15Z"
            stroke="currentColor"
            strokeWidth="1.35"
            strokeLinejoin="round"
          />
          <path
            d="M2.65 8.55L8 11.85L13.35 8.55"
            stroke="currentColor"
            strokeWidth="1.35"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
          <path
            d="M4.35 11.4L8 13.65L11.65 11.4"
            stroke="currentColor"
            strokeWidth="1.3"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      );

    case "qoder":
      return (
        <svg {...shared}>
          <circle cx="7.65" cy="7.65" r="4.65" stroke="currentColor" strokeWidth="1.5" />
          <path
            d="M10.35 10.35L13.4 13.4"
            stroke="currentColor"
            strokeWidth="1.6"
            strokeLinecap="round"
          />
        </svg>
      );

    default:
      return (
        <svg {...shared}>
          <rect
            x="3.1"
            y="3.1"
            width="9.8"
            height="9.8"
            rx="2"
            stroke="currentColor"
            strokeWidth="1.4"
          />
          <rect x="6.1" y="6.1" width="3.8" height="3.8" rx="0.75" fill="currentColor" />
        </svg>
      );
  }
}

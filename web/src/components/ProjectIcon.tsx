import {
  Activity,
  BookOpen,
  Box,
  Code2,
  Compass,
  Cpu,
  Database,
  FileText,
  FlaskConical,
  FolderGit2,
  Globe,
  Layers,
  MessageSquare,
  Rocket,
  Shield,
  Sparkles,
  Terminal,
  Wrench,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useState } from "react";

import type { ProjectIconPresetName, ZeusProjectIconView } from "../api/zeusClient";
import { cn } from "../lib/cn";
import {
  deterministicProjectIconColor,
  extractProjectInitial,
  projectIconToneVars,
} from "../lib/projectIcons";

export const PROJECT_ICON_COMPONENTS: Readonly<Record<ProjectIconPresetName, LucideIcon>> = {
  "folder-git": FolderGit2,
  terminal: Terminal,
  code: Code2,
  cpu: Cpu,
  database: Database,
  globe: Globe,
  layers: Layers,
  rocket: Rocket,
  shield: Shield,
  "book-open": BookOpen,
  flask: FlaskConical,
  sparkles: Sparkles,
  wrench: Wrench,
  compass: Compass,
  box: Box,
  activity: Activity,
  "file-text": FileText,
  "message-square": MessageSquare,
};

export interface ProjectIconProps {
  slug: string;
  name: string;
  icon?: ZeusProjectIconView | null;
  size?: "sm" | "md";
  muted?: boolean;
  isPreview?: boolean;
  className?: string;
}

export function ProjectIcon({
  slug,
  name,
  icon,
  size = "sm",
  muted = false,
  isPreview = false,
  className,
}: ProjectIconProps) {
  const customUrl = icon?.kind === "custom" ? icon.custom_url ?? null : null;
  const [imageErrorUrl, setImageErrorUrl] = useState<string | null>(null);

  useEffect(() => {
    setImageErrorUrl(null);
  }, [customUrl]);

  const boxSizeClass = size === "md" ? "size-6 rounded-md" : "size-[18px] rounded-[5px]";
  const glyphSizeClass = size === "md" ? "size-3.5" : "size-3";

  if (customUrl && imageErrorUrl !== customUrl) {
    return (
      <span
        data-project-icon={isPreview ? undefined : slug}
        data-project-icon-preview={isPreview ? slug : undefined}
        data-project-icon-kind="custom"
        aria-hidden="true"
        className={cn(
          "inline-flex shrink-0 items-center justify-center overflow-hidden bg-muted",
          boxSizeClass,
          muted && "opacity-75",
          className,
        )}
      >
        <img
          src={customUrl}
          alt=""
          draggable={false}
          className="size-full object-cover"
          onError={() => setImageErrorUrl(customUrl)}
        />
      </span>
    );
  }

  if (icon?.kind === "preset" && icon.preset_name) {
    const PresetGlyph = PROJECT_ICON_COMPONENTS[icon.preset_name] ?? FolderGit2;
    const color = icon.preset_color ?? deterministicProjectIconColor(slug);
    return (
      <span
        data-project-icon={isPreview ? undefined : slug}
        data-project-icon-preview={isPreview ? slug : undefined}
        data-project-icon-kind="preset"
        data-project-icon-preset={icon.preset_name}
        data-project-icon-color={color}
        aria-hidden="true"
        style={projectIconToneVars(color)}
        className={cn(
          "inline-flex shrink-0 items-center justify-center",
          boxSizeClass,
          muted && "opacity-75",
          className,
        )}
      >
        <PresetGlyph className={cn("shrink-0", glyphSizeClass)} strokeWidth={1.9} />
      </span>
    );
  }

  const defaultColor = deterministicProjectIconColor(slug);
  const initial = extractProjectInitial(name, slug);
  return (
    <span
      data-project-icon={isPreview ? undefined : slug}
      data-project-icon-preview={isPreview ? slug : undefined}
      data-project-icon-kind="default"
      data-project-icon-color={defaultColor}
      aria-hidden="true"
      style={projectIconToneVars(defaultColor)}
      className={cn(
        "inline-flex shrink-0 select-none items-center justify-center font-sans font-medium leading-none",
        size === "md" ? "text-xs" : "text-[11px]",
        boxSizeClass,
        muted && "opacity-75",
        className,
      )}
    >
      {initial}
    </span>
  );
}

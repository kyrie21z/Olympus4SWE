import { RotateCcw, Upload } from "lucide-react";
import {
  useEffect,
  useRef,
  useState,
  type ChangeEvent,
  type DragEvent,
} from "react";

import { ApiError } from "../api/client";
import {
  deleteZeusProjectIcon,
  updateZeusProjectIcon,
  uploadZeusProjectIcon,
  type ProjectIconColor,
  type ProjectIconPresetName,
  type ZeusProjectView,
} from "../api/zeusClient";
import { useT } from "../i18n";
import { cn } from "../lib/cn";
import {
  deterministicProjectIconColor,
  PROJECT_ICON_COLOR_LABELS,
  PROJECT_ICON_COLORS,
  PROJECT_ICON_PRESET_NAMES,
  projectIconSwatchVar,
  projectIconToneVars,
  validateProjectIconFile,
} from "../lib/projectIcons";
import { PROJECT_ICON_COMPONENTS, ProjectIcon } from "./ProjectIcon";
import { Popover, PopoverPopup, PopoverTrigger } from "./ui/popover";
import { Separator } from "./ui/separator";

export interface ProjectIconPickerProps {
  project: ZeusProjectView;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onProjectUpdated: (project: ZeusProjectView) => void;
  archived?: boolean;
  triggerClassName?: string;
}

export function ProjectIconPicker({
  project,
  open,
  onOpenChange,
  onProjectUpdated,
  archived = false,
  triggerClassName,
}: ProjectIconPickerProps) {
  const t = useT();
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const currentIcon = project.icon;
  const resolvedDefaultColor =
    currentIcon?.kind === "preset" && currentIcon.preset_color
      ? currentIcon.preset_color
      : deterministicProjectIconColor(project.slug);

  const [selectedColor, setSelectedColor] = useState<ProjectIconColor>(resolvedDefaultColor);
  const [submitting, setSubmitting] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (open) {
      setSelectedColor(resolvedDefaultColor);
      setError(null);
      setDragOver(false);
    }
  }, [open, resolvedDefaultColor]);

  const applyPreset = async (
    presetName: ProjectIconPresetName,
    presetColor: ProjectIconColor,
  ) => {
    if (submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      const response = await updateZeusProjectIcon(project.slug, {
        kind: "preset",
        preset_name: presetName,
        preset_color: presetColor,
      });
      onProjectUpdated(response.project);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : t("更新项目图标失败"));
    } finally {
      setSubmitting(false);
    }
  };

  const handleSelectColor = (color: ProjectIconColor) => {
    setSelectedColor(color);
    if (currentIcon?.kind === "preset" && currentIcon.preset_name) {
      void applyPreset(currentIcon.preset_name, color);
    }
  };

  const handleResetDefault = async () => {
    if (submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      const response = await deleteZeusProjectIcon(project.slug);
      onProjectUpdated(response.project);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : t("恢复默认项目图标失败"));
    } finally {
      setSubmitting(false);
    }
  };

  const handleUploadFile = async (file: File) => {
    if (submitting) return;
    const problem = validateProjectIconFile(file);
    if (problem === "empty") {
      setError(t("图标文件为空"));
      return;
    }
    if (problem === "too_large") {
      setError(t("图标文件不能超过 512 KB"));
      return;
    }
    if (problem === "unsupported_type") {
      setError(t("仅支持 PNG、JPEG、WebP 或 SVG 格式"));
      return;
    }

    setSubmitting(true);
    setError(null);
    try {
      const response = await uploadZeusProjectIcon(project.slug, file);
      onProjectUpdated(response.project);
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : t("上传项目图标失败"));
    } finally {
      setSubmitting(false);
      if (fileInputRef.current) {
        fileInputRef.current.value = "";
      }
    }
  };

  const handleInputChange = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.currentTarget.files?.[0];
    if (file) {
      void handleUploadFile(file);
    }
  };

  const handleDrop = (event: DragEvent<HTMLButtonElement>) => {
    event.preventDefault();
    event.stopPropagation();
    setDragOver(false);
    const file = event.dataTransfer.files?.[0];
    if (file) {
      void handleUploadFile(file);
    }
  };

  const isDefault = !currentIcon || currentIcon.kind === "default";

  return (
    <Popover open={open} onOpenChange={onOpenChange}>
      <PopoverTrigger
        type="button"
        data-project-icon-trigger={project.slug}
        title={t("更改项目图标")}
        aria-label={`${project.name} ${t("更改项目图标")}`}
        className={cn(
          "inline-flex size-5 shrink-0 cursor-pointer items-center justify-center rounded-md transition-[background-color,transform] duration-150 hover:bg-sidebar-row-selected active:scale-95 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
          open && "bg-sidebar-row-selected",
          triggerClassName,
        )}
        onClick={(event) => {
          event.stopPropagation();
        }}
      >
        <ProjectIcon
          slug={project.slug}
          name={project.name}
          icon={project.icon}
          size="sm"
          muted={archived}
        />
      </PopoverTrigger>

      <PopoverPopup
        side="right"
        align="start"
        sideOffset={8}
        data-project-icon-picker={project.slug}
        className="w-[264px] p-3"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="flex items-center justify-between gap-2">
          <div className="flex min-w-0 items-center gap-2">
            <ProjectIcon
              slug={project.slug}
              name={project.name}
              icon={project.icon}
              size="md"
              isPreview
            />
            <span className="truncate text-xs font-medium text-popover-foreground">
              {t("项目图标")}
            </span>
          </div>
          <button
            type="button"
            data-project-icon-reset={project.slug}
            disabled={submitting || isDefault}
            className={cn(
              "inline-flex shrink-0 cursor-pointer items-center gap-1 rounded-md px-1.5 py-1 text-3xs font-medium text-muted-foreground outline-none transition-colors hover:bg-accent hover:text-accent-foreground focus-visible:ring-1 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-45",
            )}
            onClick={() => void handleResetDefault()}
          >
            <RotateCcw className="size-3 shrink-0" />
            <span>{t("恢复默认")}</span>
          </button>
        </div>

        <div className="mt-2.5">
          <div className="mb-1.5 text-3xs text-muted-foreground">{t("图标配色")}</div>
          <div
            role="radiogroup"
            aria-label={t("图标配色")}
            className="flex items-center justify-between gap-1"
          >
            {PROJECT_ICON_COLORS.map((color) => {
              const isSelected = selectedColor === color;
              return (
                <button
                  key={color}
                  type="button"
                  role="radio"
                  aria-checked={isSelected}
                  aria-label={t(PROJECT_ICON_COLOR_LABELS[color])}
                  title={t(PROJECT_ICON_COLOR_LABELS[color])}
                  data-project-icon-color-option={color}
                  disabled={submitting}
                  className={cn(
                    "inline-flex size-6 cursor-pointer items-center justify-center rounded-md transition-[background-color,transform] duration-150 hover:bg-accent active:scale-95 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                    isSelected && "bg-accent",
                  )}
                  onClick={() => handleSelectColor(color)}
                >
                  <span
                    aria-hidden="true"
                    style={{ backgroundColor: projectIconSwatchVar(color) }}
                    className={cn(
                      "block size-3.5 rounded-full transition-transform",
                      isSelected && "ring-2 ring-ring ring-offset-1 ring-offset-popover",
                    )}
                  />
                </button>
              );
            })}
          </div>
        </div>

        <div className="mt-2.5">
          <div className="mb-1.5 text-3xs text-muted-foreground">{t("选择图标")}</div>
          <div className="grid grid-cols-6 gap-1">
            {PROJECT_ICON_PRESET_NAMES.map((presetName) => {
              const IconGlyph = PROJECT_ICON_COMPONENTS[presetName];
              const isActive =
                currentIcon?.kind === "preset" && currentIcon.preset_name === presetName;
              return (
                <button
                  key={presetName}
                  type="button"
                  aria-label={presetName}
                  aria-pressed={isActive}
                  title={presetName}
                  data-project-icon-preset-option={presetName}
                  disabled={submitting}
                  style={isActive ? projectIconToneVars(selectedColor) : undefined}
                  className={cn(
                    "inline-flex size-8 cursor-pointer items-center justify-center rounded-md transition-[background-color,color,transform] duration-150 active:scale-95 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                    isActive
                      ? "ring-1 ring-ring"
                      : "text-muted-foreground hover:bg-accent hover:text-accent-foreground",
                  )}
                  onClick={() => void applyPreset(presetName, selectedColor)}
                >
                  <IconGlyph className="size-3.5 shrink-0" strokeWidth={1.85} />
                </button>
              );
            })}
          </div>
        </div>

        <Separator className="my-2.5" />

        <div>
          <input
            ref={fileInputRef}
            type="file"
            accept=".svg,.png,.jpg,.jpeg,.webp,image/svg+xml,image/png,image/jpeg,image/webp"
            data-project-icon-file-input={project.slug}
            className="sr-only"
            onChange={handleInputChange}
          />
          <button
            type="button"
            data-project-icon-upload-zone={project.slug}
            disabled={submitting}
            onClick={() => fileInputRef.current?.click()}
            onDragOver={(event) => {
              event.preventDefault();
              event.stopPropagation();
              setDragOver(true);
            }}
            onDragLeave={(event) => {
              event.preventDefault();
              event.stopPropagation();
              setDragOver(false);
            }}
            onDrop={handleDrop}
            className={cn(
              "flex w-full cursor-pointer flex-col items-center justify-center gap-1 rounded-lg bg-muted/65 px-2.5 py-2 text-center transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-55",
              dragOver && "bg-accent ring-1 ring-ring",
            )}
          >
            <span className="inline-flex items-center gap-1.5 text-xs font-medium text-popover-foreground">
              <Upload className="size-3.5 shrink-0 text-muted-foreground" />
              <span>{submitting ? t("正在上传图标…") : t("点击选择或拖拽图片 / SVG")}</span>
            </span>
            <span className="text-3xs text-muted-foreground">
              {t("支持 PNG / JPG / WebP / SVG，≤ 512 KB")}
            </span>
          </button>
        </div>

        {error && (
          <p
            role="alert"
            data-project-icon-error={project.slug}
            className="mt-2 text-3xs text-error-foreground"
          >
            {error}
          </p>
        )}
      </PopoverPopup>
    </Popover>
  );
}

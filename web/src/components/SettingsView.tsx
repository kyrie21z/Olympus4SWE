/*
 * Workspace Settings View (/settings)
 * Appearance (theme, Olympus Gold & accent presets, Claude-inspired font pairings,
 * font size scale, language) and Default Model / External Harness configuration.
 */
import {
  Bell,
  Check,
  Clock,
  Cpu,
  Globe,
  Keyboard,
  Layers,
  Moon,
  Palette,
  PanelRightOpen,
  RefreshCw,
  RotateCcw,
  Sparkles,
  Sun,
  Type,
  Volume2,
  Wallet,
  Wrench,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";

import { fetchProviders, getModelDefaults, updateModelDefaults } from "../api/client";
import type { ModelSlotConfig, ProviderStatus, RoleModelDefaults } from "../api/types";
import {
  distillZeusThread,
  getZeusEngineStatus,
  getZeusRuntimeConfig,
  updateZeusRuntimeConfig,
  type ZeusEngineStatusResponse,
  type ZeusRuntimeConfig,
} from "../api/zeusClient";
import { useI18n } from "../i18n";
import { cn } from "../lib/cn";
import { playGentleNotificationChime } from "../lib/notificationAudio";
import {
  resetAppearancePreferences,
  setSendShortcut,
  updatePreferences,
  usePreferences,
  useSendShortcut,
  type AccentPreset,
  type FontPreset,
  type FontSizePreset,
  type SendShortcutMode,
} from "../state/preferences";
import { formatModelSlotSummary, ModelSlotPicker } from "./ModelSlotPicker";
import { OlympusMark } from "./OlympusMark";
import { Button } from "./ui/button";
import { Kbd } from "./ui/kbd";
import { Separator } from "./ui/separator";
import { StatusDot } from "./ui/status-dot";

const DEFAULT_SLOT: ModelSlotConfig = {
  kind: "auto",
  provider: null,
  model: null,
  thinking_level: null,
};

const DEFAULT_ROLE_MODELS: RoleModelDefaults = {
  primary: DEFAULT_SLOT,
  worker: DEFAULT_SLOT,
};

function formatTokens(count: number): string {
  if (!Number.isFinite(count) || count <= 0) return "0";
  if (count >= 1_000_000) return `${(count / 1_000_000).toFixed(1)}M`;
  if (count >= 1_000) return `${(count / 1_000).toFixed(1)}k`;
  return String(count);
}

const ACCENT_OPTIONS: { id: AccentPreset; label: string; subtitle: string; swatchClass: string }[] =
  [
    {
      id: "gold",
      label: "Olympus 金",
      subtitle: "默认 · 圣山鎏金",
      swatchClass: "bg-[var(--swatch-gold)]",
    },
    {
      id: "indigo",
      label: "深海靛蓝",
      subtitle: "经典工程蓝紫",
      swatchClass: "bg-[var(--swatch-indigo)]",
    },
    {
      id: "emerald",
      label: "月桂翡翠",
      subtitle: "沉静青绿",
      swatchClass: "bg-[var(--swatch-emerald)]",
    },
    {
      id: "crimson",
      label: "朱砂暖红",
      subtitle: "克制赤红",
      swatchClass: "bg-[var(--swatch-crimson)]",
    },
    {
      id: "graphite",
      label: "黑曜石墨",
      subtitle: "极简无彩",
      swatchClass: "bg-[var(--swatch-graphite)]",
    },
  ];

const FONT_OPTIONS: {
  id: FontPreset;
  label: string;
  desc: string;
  sampleClass: string;
  sampleText: string;
}[] = [
  {
    id: "editorial",
    label: "Editorial 混排",
    desc: "默认 · 衬线展示标题 + 温润无衬线正文（Claude 风格）",
    sampleClass: "font-editorial-serif",
    sampleText: "Aa 圣山",
  },
  {
    id: "sans",
    label: "现代无衬线",
    desc: "全站干净中性无衬线，高密度工作台体验",
    sampleClass: "font-editorial-sans",
    sampleText: "Aa 圣山",
  },
  {
    id: "serif",
    label: "古典衬线",
    desc: "标题与对话正文均为典雅衬线，适合长篇思辨阅读",
    sampleClass: "font-editorial-serif",
    sampleText: "Aa 圣山",
  },
  {
    id: "mono",
    label: "工程师等宽",
    desc: "全界面等宽字形，代码与协议对齐一致",
    sampleClass: "font-editorial-mono",
    sampleText: "Aa 圣山",
  },
];

const SIZE_OPTIONS: { id: FontSizePreset; label: string; scale: string }[] = [
  { id: "sm", label: "紧凑", scale: "94%" },
  { id: "md", label: "标准", scale: "100%" },
  { id: "lg", label: "舒适", scale: "112%" },
  { id: "xl", label: "宽松", scale: "125%" },
];

const IDLE_DISTILL_OPTIONS: { minutes: number; label: string }[] = [
  { minutes: 0, label: "关闭" },
  { minutes: 15, label: "15 分钟" },
  { minutes: 20, label: "20 分钟" },
  { minutes: 30, label: "30 分钟" },
  { minutes: 60, label: "60 分钟" },
];

export interface SettingsViewProps {
  theme: "light" | "dark";
  onSetTheme: (theme: "light" | "dark") => void;
  activeThreadId?: string | null;
  onRuntimeConfigChanged?: (cfg: ZeusRuntimeConfig) => void;
  onDistilled?: () => void;
}

export function SettingsView({
  theme,
  onSetTheme,
  activeThreadId,
  onRuntimeConfigChanged,
  onDistilled,
}: SettingsViewProps) {
  const { locale, setLocale, t } = useI18n();
  const prefs = usePreferences();
  const sendShortcut = useSendShortcut();
  const [notificationPermission, setNotificationPermission] = useState<
    NotificationPermission | "unsupported"
  >(() =>
    typeof Notification === "undefined" ? "unsupported" : Notification.permission,
  );

  const handleToggleDesktopNotifications = useCallback(async () => {
    const nextEnabled = !prefs.desktopNotifications;
    updatePreferences({ desktopNotifications: nextEnabled });
    if (
      nextEnabled &&
      typeof Notification !== "undefined" &&
      Notification.permission === "default"
    ) {
      try {
        const result = await Notification.requestPermission();
        setNotificationPermission(result);
      } catch {
        // Ignore restricted browser permission prompts.
      }
    }
  }, [prefs.desktopNotifications]);

  const handleRequestNotificationPermission = useCallback(async () => {
    if (typeof Notification === "undefined") return;
    try {
      const result = await Notification.requestPermission();
      setNotificationPermission(result);
    } catch {
      // Ignore restricted browser permission prompts.
    }
  }, []);
  const [engine, setEngine] = useState<ZeusEngineStatusResponse | null>(null);
  const [catalog, setCatalog] = useState<ProviderStatus[]>([]);
  const [refreshingCatalog, setRefreshingCatalog] = useState(false);
  const [roleDefaults, setRoleDefaults] = useState<RoleModelDefaults>(DEFAULT_ROLE_MODELS);
  const [savingDefaults, setSavingDefaults] = useState(false);
  const [savedDefaultsNotice, setSavedDefaultsNotice] = useState(false);
  const [defaultsError, setDefaultsError] = useState<string | null>(null);

  const [runtimeCfg, setRuntimeCfg] = useState<ZeusRuntimeConfig>({
    idle_distill_minutes: 20,
    router_provider: null,
    router_model: null,
    auto_pull_project_drawer: true,
  });
  const [routerModelDraft, setRouterModelDraft] = useState("");
  const [savingRuntime, setSavingRuntime] = useState(false);
  const [savedRuntimeNotice, setSavedRuntimeNotice] = useState(false);
  const [distillingNow, setDistillingNow] = useState(false);
  const [distillFeedback, setDistillFeedback] = useState<string | null>(null);

  const loadEngine = useCallback(async (refresh = false) => {
    if (refresh) setRefreshingCatalog(true);
    try {
      const [provRes, defaultsRes, nextEngine, rt] = await Promise.all([
        fetchProviders(refresh).catch(() => null),
        getModelDefaults().catch(() => null),
        getZeusEngineStatus(refresh).catch(() => null),
        getZeusRuntimeConfig().catch(() => null),
      ]);
      if (provRes?.providers) {
        setCatalog(provRes.providers);
      }
      if (defaultsRes?.defaults) {
        setRoleDefaults(defaultsRes.defaults);
      }
      if (nextEngine) {
        setEngine(nextEngine);
      }
      if (rt?.config) {
        setRuntimeCfg(rt.config);
        setRouterModelDraft(rt.config.router_model ?? "");
      }
    } catch {
      // Keep page interactive offline.
    } finally {
      if (refresh) setRefreshingCatalog(false);
    }
  }, []);

  useEffect(() => {
    void loadEngine(false);
  }, [loadEngine]);

  const apiProviders = useMemo(
    () =>
      catalog
        .filter((entry) => entry.kind !== "driver")
        .sort((a, b) => Number(Boolean(b.configured)) - Number(Boolean(a.configured))),
    [catalog],
  );

  const primarySlot: ModelSlotConfig = roleDefaults.primary ?? DEFAULT_SLOT;
  const workerSlot: ModelSlotConfig = roleDefaults.worker ?? DEFAULT_SLOT;

  async function saveRoleSlot(slot: "primary" | "worker", nextValue: ModelSlotConfig) {
    setSavingDefaults(true);
    setDefaultsError(null);
    const optimistic: RoleModelDefaults = { ...roleDefaults, [slot]: nextValue };
    setRoleDefaults(optimistic);
    try {
      const res = await updateModelDefaults({ [slot]: nextValue });
      setRoleDefaults(res.defaults);
      if (slot === "primary") {
        const savedPrimary = res.defaults.primary ?? DEFAULT_SLOT;
        if (savedPrimary.kind === "api" && savedPrimary.provider) {
          updatePreferences({
            defaultProvider: savedPrimary.provider,
            defaultModel: savedPrimary.model ?? null,
          });
        } else {
          updatePreferences({ defaultProvider: null, defaultModel: null });
        }
      }
      setSavedDefaultsNotice(true);
      window.setTimeout(() => setSavedDefaultsNotice(false), 2000);
    } catch (err) {
      setDefaultsError(err instanceof Error ? err.message : t("保存默认模型配置失败"));
    } finally {
      setSavingDefaults(false);
    }
  }

  async function resetRoleDefaults() {
    setSavingDefaults(true);
    setDefaultsError(null);
    try {
      const res = await updateModelDefaults({ reset: true });
      setRoleDefaults(res.defaults);
      updatePreferences({ defaultProvider: null, defaultModel: null });
      setSavedDefaultsNotice(true);
      window.setTimeout(() => setSavedDefaultsNotice(false), 2000);
    } catch (err) {
      setDefaultsError(err instanceof Error ? err.message : t("保存默认模型配置失败"));
    } finally {
      setSavingDefaults(false);
    }
  }

  async function patchRuntime(
    patch: Parameters<typeof updateZeusRuntimeConfig>[0],
  ) {
    setSavingRuntime(true);
    try {
      const res = await updateZeusRuntimeConfig(patch);
      setRuntimeCfg(res.config);
      setRouterModelDraft(res.config.router_model ?? "");
      onRuntimeConfigChanged?.(res.config);
      setSavedRuntimeNotice(true);
      window.setTimeout(() => setSavedRuntimeNotice(false), 1800);
    } catch {
      // Keep interactive offline.
    } finally {
      setSavingRuntime(false);
    }
  }

  async function handleDistillNow() {
    if (!activeThreadId || distillingNow) return;
    setDistillingNow(true);
    setDistillFeedback(null);
    try {
      const res = await distillZeusThread(activeThreadId);
      if (res.digest) {
        setDistillFeedback(
          t("已提炼 gen#{gen} 要点（{count} 条消息）并开启新上下文窗口。", {
            gen: res.digest.generation,
            count: res.digest.message_count,
          }),
        );
        onDistilled?.();
      } else {
        setDistillFeedback(t("当前上下文窗口暂无待提炼的新对话。"));
      }
    } catch (err) {
      setDistillFeedback(err instanceof Error ? err.message : t("提炼当前对话要点失败"));
    } finally {
      setDistillingNow(false);
    }
  }

  return (
    <div
      id="settings-page"
      className="mx-auto flex w-full max-w-3xl flex-col gap-6 px-5 py-7 sm:px-8"
    >
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex flex-col gap-1">
          <h1 className="font-display text-2xl font-medium tracking-tight text-foreground">
            {t("工作台设置")}
          </h1>
          <p className="text-sm text-muted-foreground">
            {t("自定义 Olympus4SWE 的外观主题、字体排版与默认推理模型，设置即时生效并保存在本机浏览器。")}
          </p>
        </div>
        <Button
          type="button"
          id="settings-reset-appearance"
          variant="outline"
          size="sm"
          onClick={() => resetAppearancePreferences()}
        >
          <RotateCcw className="size-3.5" />
          <span>{t("恢复默认外观")}</span>
        </Button>
      </header>

      {/* ── Appearance: Theme & Accent ── */}
      <section className="flex flex-col gap-5 border-t border-border/60 pt-5">
        <div className="flex items-center gap-2">
          <Palette className="size-4 text-muted-foreground" />
          <h2 className="text-sm font-medium tracking-tight text-foreground">{t("主题与强调色")}</h2>
        </div>

        <div className="flex flex-col gap-5">
          {/* Light / Dark */}
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <div className="text-sm font-medium text-foreground">{t("外观模式")}</div>
              <div className="text-xs text-muted-foreground">
                {t("在柔和石膏浅色与黑曜石深色之间切换")}
              </div>
            </div>
            <div
              className="inline-flex items-center gap-1 rounded-lg border border-border/80 bg-secondary/45 p-0.5"
              role="radiogroup"
              aria-label={t("外观模式")}
            >
              <button
                type="button"
                role="radio"
                aria-checked={theme === "light"}
                data-settings-theme="light"
                className={cn(
                  "inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-md px-3 text-xs font-medium transition-colors",
                  theme === "light"
                    ? "bg-card text-foreground"
                    : "text-muted-foreground hover:text-foreground",
                )}
                onClick={() => onSetTheme("light")}
              >
                <Sun className="size-3.5" />
                <span>{t("浅色")}</span>
              </button>
              <button
                type="button"
                role="radio"
                aria-checked={theme === "dark"}
                data-settings-theme="dark"
                className={cn(
                  "inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-md px-3 text-xs font-medium transition-colors",
                  theme === "dark"
                    ? "bg-card text-foreground"
                    : "text-muted-foreground hover:text-foreground",
                )}
                onClick={() => onSetTheme("dark")}
              >
                <Moon className="size-3.5" />
                <span>{t("深色")}</span>
              </button>
            </div>
          </div>

          <Separator />

          {/* Accent Presets */}
          <div className="flex flex-col gap-3">
            <div>
              <div className="text-sm font-medium text-foreground">{t("强调色")}</div>
              <div className="text-xs text-muted-foreground">
                {t("默认使用 Olympus 圣山金，影响主操作按钮、选中高亮与焦点环")}
              </div>
            </div>
            <div
              className="grid grid-cols-2 gap-2.5 sm:grid-cols-5"
              role="radiogroup"
              aria-label={t("强调色")}
            >
              {ACCENT_OPTIONS.map((opt) => {
                const active = prefs.accent === opt.id;
                return (
                  <button
                    key={opt.id}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    data-settings-accent={opt.id}
                    className={cn(
                      "flex cursor-pointer flex-col items-start gap-2 rounded-lg border p-3 text-left transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring",
                      active
                        ? "border-foreground/45 bg-secondary/50"
                        : "border-border/70 bg-transparent hover:border-border hover:bg-secondary/30",
                    )}
                    onClick={() => updatePreferences({ accent: opt.id })}
                  >
                    <div className="flex w-full items-center justify-between">
                      <span
                        className={cn(
                          "inline-block size-4 rounded-full border border-border/70",
                          opt.swatchClass,
                        )}
                      />
                      {active && <Check className="size-3.5 text-foreground" />}
                    </div>
                    <div className="flex flex-col gap-0.5">
                      <span className="text-xs font-medium text-foreground">{t(opt.label)}</span>
                      <span className="text-2xs leading-tight text-muted-foreground">
                        {t(opt.subtitle)}
                      </span>
                    </div>
                  </button>
                );
              })}
            </div>
          </div>

          <Separator />

          {/* Language */}
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <Globe className="size-4 text-muted-foreground" />
              <div>
                <div className="text-sm font-medium text-foreground">{t("界面语言")}</div>
                <div className="text-xs text-muted-foreground">
                  {t("切换工作台界面与状态标签语言")}
                </div>
              </div>
            </div>
            <div className="inline-flex items-center gap-1 rounded-lg border border-border/80 bg-secondary/45 p-0.5">
              <button
                type="button"
                data-settings-locale="zh"
                className={cn(
                  "h-7 cursor-pointer rounded-md px-3 text-xs font-medium transition-colors",
                  locale === "zh"
                    ? "bg-card text-foreground"
                    : "text-muted-foreground hover:text-foreground",
                )}
                onClick={() => setLocale("zh")}
              >
                简体中文
              </button>
              <button
                type="button"
                data-settings-locale="en"
                className={cn(
                  "h-7 cursor-pointer rounded-md px-3 text-xs font-medium transition-colors",
                  locale === "en"
                    ? "bg-card text-foreground"
                    : "text-muted-foreground hover:text-foreground",
                )}
                onClick={() => setLocale("en")}
              >
                English
              </button>
            </div>
          </div>
        </div>
      </section>

      {/* ── Typography (Claude-inspired Font Pairing & Size) ── */}
      <section className="flex flex-col gap-5 border-t border-border/60 pt-5">
        <div className="flex items-center gap-2">
          <Type className="size-4 text-muted-foreground" />
          <h2 className="text-sm font-medium tracking-tight text-foreground">{t("字体与字号")}</h2>
        </div>

        <div className="flex flex-col gap-5">
          <div
            className="grid grid-cols-1 gap-2.5 sm:grid-cols-2"
            role="radiogroup"
            aria-label={t("字体风格")}
          >
            {FONT_OPTIONS.map((opt) => {
              const active = prefs.fontPreset === opt.id;
              return (
                <button
                  key={opt.id}
                  type="button"
                  role="radio"
                  aria-checked={active}
                  data-settings-font={opt.id}
                  className={cn(
                    "flex cursor-pointer flex-col gap-2 rounded-lg border p-3.5 text-left transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring",
                    active
                      ? "border-foreground/45 bg-secondary/50"
                      : "border-border/70 bg-transparent hover:border-border hover:bg-secondary/30",
                  )}
                  onClick={() => updatePreferences({ fontPreset: opt.id })}
                >
                  <div className="flex items-baseline justify-between gap-2">
                    <span className={cn("text-xl font-medium text-foreground", opt.sampleClass)}>
                      {opt.sampleText}
                    </span>
                    <div className="flex items-center gap-1.5">
                      <span className="text-xs font-medium text-foreground">{t(opt.label)}</span>
                      {active && <Check className="size-3.5 text-foreground" />}
                    </div>
                  </div>
                  <p className="text-xs leading-relaxed text-muted-foreground">{t(opt.desc)}</p>
                </button>
              );
            })}
          </div>

          <Separator />

          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <div className="text-sm font-medium text-foreground">{t("文字大小")}</div>
              <div className="text-xs text-muted-foreground">
                {t("按比例缩放对话正文、侧边栏与便签卡片字号")}
              </div>
            </div>
            <div
              className="inline-flex items-center gap-1 rounded-lg border border-border/80 bg-secondary/45 p-0.5"
              role="radiogroup"
              aria-label={t("文字大小")}
            >
              {SIZE_OPTIONS.map((opt) => {
                const active = prefs.fontSize === opt.id;
                return (
                  <button
                    key={opt.id}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    data-settings-size={opt.id}
                    className={cn(
                      "inline-flex h-7 cursor-pointer items-center gap-1 rounded-md px-2.5 text-xs font-medium transition-colors",
                      active
                        ? "bg-card text-foreground"
                        : "text-muted-foreground hover:text-foreground",
                    )}
                    onClick={() => updatePreferences({ fontSize: opt.id })}
                  >
                    <span>{t(opt.label)}</span>
                    <span className="font-mono text-2xs text-muted-foreground">{opt.scale}</span>
                  </button>
                );
              })}
            </div>
          </div>

          {/* Live Typography Preview */}
          <div className="rounded-lg bg-secondary/35 p-4">
            <div className="mb-2 flex items-center gap-2">
              <OlympusMark size={20} />
              <span className="font-display text-lg font-medium tracking-tight text-foreground">
                {t("今天要推进什么？")}
              </span>
            </div>
            <p className="text-sm leading-relaxed text-muted-foreground">
              {t(
                "Zeus 作为你的常驻工程中枢持续在线，跨阶段保留上下文交接与项目记忆，只在关键分叉请求你拍板。",
              )}
            </p>
          </div>
        </div>
      </section>

      {/* ── Composer & Keyboard Shortcuts ── */}
      <section
        id="settings-shortcuts-section"
        className="flex flex-col gap-4 border-t border-border/60 pt-5"
      >
        <div className="flex items-center gap-2">
          <Keyboard className="size-4 text-muted-foreground" />
          <h2 className="text-sm font-medium tracking-tight text-foreground">
            {t("输入与快捷键")}
          </h2>
        </div>

        <div className="flex flex-col gap-4">
          <div>
            <div className="text-sm font-medium text-foreground">{t("消息发送快捷键")}</div>
            <div className="text-xs text-muted-foreground">
              {t("自定义 Zeus 输入框的发送与换行按键，设置即时生效并保存在本机浏览器。")}
            </div>
          </div>

          <div
            id="settings-send-shortcut-group"
            className="grid grid-cols-1 gap-2.5 sm:grid-cols-2"
            role="radiogroup"
            aria-label={t("消息发送快捷键")}
          >
            {(
              [
                {
                  id: "enter" as SendShortcutMode,
                  label: "Enter 发送（Shift+Enter 换行）",
                  desc: "单行快速发送，按 Shift+Enter 插入换行",
                  kbd: "↵",
                },
                {
                  id: "mod_enter" as SendShortcutMode,
                  label: "Ctrl/⌘+Enter 发送（Enter 换行）",
                  desc: "适合多行长文编辑，按 Ctrl+Enter 或 ⌘+Enter 发送",
                  kbd: "Ctrl/⌘↵",
                },
              ] as const
            ).map((opt) => {
              const active = sendShortcut === opt.id;
              return (
                <button
                  key={opt.id}
                  id={`settings-send-shortcut-${opt.id}`}
                  type="button"
                  role="radio"
                  aria-checked={active}
                  data-settings-send-shortcut={opt.id}
                  className={cn(
                    "flex cursor-pointer flex-col gap-2 rounded-lg border p-3.5 text-left transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring",
                    active
                      ? "border-foreground/45 bg-secondary/50"
                      : "border-border/70 bg-transparent hover:border-border hover:bg-secondary/30",
                  )}
                  onClick={() => setSendShortcut(opt.id)}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-medium text-foreground">{t(opt.label)}</span>
                    <div className="flex shrink-0 items-center gap-1.5">
                      <Kbd className="shrink-0 text-2xs">{opt.kbd}</Kbd>
                      {active && <Check className="size-3.5 text-foreground" />}
                    </div>
                  </div>
                  <p className="m-0 text-xs leading-relaxed text-muted-foreground">{t(opt.desc)}</p>
                </button>
              );
            })}
          </div>

          <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 rounded-lg bg-secondary/35 px-3.5 py-2.5 text-xs text-muted-foreground">
            <span className="inline-flex items-center gap-1.5">
              <Kbd className="text-2xs">↑</Kbd>
              <Kbd className="text-2xs">↓</Kbd>
              <span>{t("回溯已发送历史（首/末行触发）")}</span>
            </span>
            <span className="inline-flex items-center gap-1.5">
              <Kbd className="text-2xs">Shift+↑</Kbd>
              <Kbd className="text-2xs">Shift+↓</Kbd>
              <span>{t("在对话消息间快速跳转")}</span>
            </span>
            <span className="inline-flex items-center gap-1.5">
              <Kbd className="text-2xs">Esc</Kbd>
              <span>{t("历史态下还原草稿")}</span>
            </span>
          </div>
        </div>
      </section>

      {/* ── Background Completion Notifications & Audio Chime ── */}
      <section
        id="settings-notifications-section"
        className="flex flex-col gap-4 border-t border-border/60 pt-5"
      >
        <div className="flex items-center gap-2">
          <Bell className="size-4 text-muted-foreground" />
          <h2 className="text-sm font-medium tracking-tight text-foreground">
            {t("后台通知与提醒")}
          </h2>
        </div>

        <p className="m-0 text-xs leading-relaxed text-muted-foreground">
          {t("仅在当前标签页处于后台或失焦状态，且后台委派/运行进入完工、失败或新出现待拍板事项时提醒，前台专注时绝不打扰。")}
        </p>

        <div className="flex flex-col divide-y divide-border/50 rounded-lg border border-border/70">
          {/* Desktop Notification Toggle */}
          <div className="flex items-center justify-between gap-4 px-3.5 py-3">
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-xs font-medium text-foreground">
                  {t("桌面完工通知")}
                </span>
                <span className="font-mono text-2xs text-muted-foreground">
                  {notificationPermission === "granted"
                    ? t("已授权")
                    : notificationPermission === "denied"
                      ? t("浏览器已拦截")
                      : notificationPermission === "default"
                        ? t("待授权")
                        : t("当前环境不支持")}
                </span>
              </div>
              <p className="m-0 mt-0.5 text-xs text-muted-foreground">
                {t("触发系统桌面通知，点击通知可直接聚焦窗口并跳转至对应线程或运行详情。")}
              </p>
            </div>
            <div className="flex shrink-0 items-center gap-2">
              {prefs.desktopNotifications && notificationPermission === "default" && (
                <button
                  type="button"
                  id="settings-request-notification-permission"
                  className="cursor-pointer rounded-md px-2 py-1 text-2xs font-medium text-primary transition-colors hover:bg-secondary/60"
                  onClick={() => void handleRequestNotificationPermission()}
                >
                  {t("授权通知")}
                </button>
              )}
              <button
                type="button"
                id="settings-desktop-notifications-toggle"
                role="switch"
                aria-checked={prefs.desktopNotifications}
                aria-label={t("桌面完工通知")}
                className={cn(
                  "relative inline-flex h-5 w-9 shrink-0 cursor-pointer items-center rounded-full transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring",
                  prefs.desktopNotifications ? "bg-foreground" : "bg-muted-foreground/30",
                )}
                onClick={() => void handleToggleDesktopNotifications()}
              >
                <span
                  aria-hidden="true"
                  className={cn(
                    "pointer-events-none inline-block size-3.5 rounded-full bg-background transition-transform",
                    prefs.desktopNotifications ? "translate-x-4.5" : "translate-x-1",
                  )}
                />
              </button>
            </div>
          </div>

          {/* Gentle Sound Chime Toggle */}
          <div className="flex items-center justify-between gap-4 px-3.5 py-3">
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2">
                <Volume2 className="size-3.5 shrink-0 text-muted-foreground" />
                <span className="text-xs font-medium text-foreground">
                  {t("提示音")}
                </span>
              </div>
              <p className="m-0 mt-0.5 text-xs text-muted-foreground">
                {t("后台任务完工或待人工拍板时播放轻柔 WebAudio 提示音（内置防刷屏冷却）。")}
              </p>
            </div>
            <div className="flex shrink-0 items-center gap-2">
              <button
                type="button"
                id="settings-notification-sound-preview"
                className="cursor-pointer rounded-md px-2 py-1 text-2xs font-medium text-muted-foreground transition-colors hover:bg-secondary/60 hover:text-foreground"
                onClick={() =>
                  void playGentleNotificationChime("completion", { bypassCooldown: true })
                }
              >
                {t("试听")}
              </button>
              <button
                type="button"
                id="settings-notification-sound-toggle"
                role="switch"
                aria-checked={prefs.notificationSound}
                aria-label={t("提示音")}
                className={cn(
                  "relative inline-flex h-5 w-9 shrink-0 cursor-pointer items-center rounded-full transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring",
                  prefs.notificationSound ? "bg-foreground" : "bg-muted-foreground/30",
                )}
                onClick={() =>
                  updatePreferences({ notificationSound: !prefs.notificationSound })
                }
              >
                <span
                  aria-hidden="true"
                  className={cn(
                    "pointer-events-none inline-block size-3.5 rounded-full bg-background transition-transform",
                    prefs.notificationSound ? "translate-x-4.5" : "translate-x-1",
                  )}
                />
              </button>
            </div>
          </div>
        </div>
      </section>

      {/* ── Models & External Harnesses (Dual-Tier Role Defaults) ── */}
      <section
        id="settings-models-section"
        className="flex flex-col gap-5 border-t border-border/60 pt-5"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Cpu className="size-4 text-muted-foreground" />
            <h2 className="text-sm font-medium tracking-tight text-foreground">
              {t("默认模型与外部驱动")}
            </h2>
            {savedDefaultsNotice && (
              <span className="inline-flex items-center gap-1 text-2xs font-medium text-muted-foreground">
                <StatusDot tone="ok" className="size-1.5" />
                {t("已持久化")}
              </span>
            )}
          </div>
          <div className="flex items-center gap-1.5">
            <Button
              type="button"
              id="settings-refresh-models"
              variant="ghost"
              size="xs"
              disabled={refreshingCatalog}
              onClick={() => void loadEngine(true)}
            >
              <RefreshCw className={cn("size-3", refreshingCatalog && "animate-spin")} />
              <span>{refreshingCatalog ? t("探测中…") : t("刷新模型目录")}</span>
            </Button>
            <Button
              type="button"
              id="settings-reset-models"
              variant="ghost"
              size="xs"
              disabled={savingDefaults}
              onClick={() => void resetRoleDefaults()}
            >
              <RotateCcw className="size-3" />
              <span>{t("恢复默认")}</span>
            </Button>
          </div>
        </div>

        <div className="flex flex-col gap-5">
          <p className="text-xs leading-relaxed text-muted-foreground">
            {t(
              "按角色配置双档默认模型（驱动/提供方 → 模型列表 → 思考档位），持久化保存于 $OLYMPUS_HOME/model_defaults.json，不污染业务仓库；新建 Run、Zeus 与 Hermes 默认继承，且允许单次内联覆盖。",
            )}
          </p>

          {defaultsError && (
            <div
              role="alert"
              className="rounded-lg border border-error/30 bg-error-surface px-3.5 py-2.5 text-xs text-error-foreground"
            >
              {defaultsError}
            </div>
          )}

          {/* Tier 1: Primary (Orchestration / Planning / Design / Review) */}
          <div
            id="settings-tier-primary"
            className="flex flex-col gap-3.5"
          >
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div className="flex items-start gap-2.5">
                <Layers className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <h3 className="text-sm font-medium text-foreground">
                      {t("高级模型（主控 / 规划 / 审校）")}
                    </h3>
                    <span className="font-mono text-2xs text-muted-foreground">
                      stage · reviewer · Zeus
                    </span>
                  </div>
                  <p className="mt-0.5 text-xs text-muted-foreground">
                    {t("用于需求对齐、架构设计、代码审校以及 Zeus / Hermes 主控推理")}
                  </p>
                </div>
              </div>
              <span className="inline-flex max-w-[380px] items-center gap-1.5 font-mono text-xs text-muted-foreground tabular-nums">
                <StatusDot
                  tone={primarySlot.kind === "auto" ? "muted" : "ok"}
                  className="size-1.5"
                />
                <span className="truncate">
                  {formatModelSlotSummary(primarySlot, t("自动选择"))}
                </span>
              </span>
            </div>

            <ModelSlotPicker
              slotKey="primary"
              value={primarySlot}
              catalog={catalog}
              disabled={savingDefaults}
              onChange={(nextSlot) => void saveRoleSlot("primary", nextSlot)}
            />
          </div>

          <Separator />

          {/* Tier 2: Worker (Execution / Coding Worker) */}
          <div
            id="settings-tier-worker"
            className="flex flex-col gap-3.5"
          >
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div className="flex items-start gap-2.5">
                <Wrench className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <h3 className="text-sm font-medium text-foreground">
                      {t("执行模型（低级 / 编码 Worker）")}
                    </h3>
                    <span className="font-mono text-2xs text-muted-foreground">
                      worker_driver
                    </span>
                  </div>
                  <p className="mt-0.5 text-xs text-muted-foreground">
                    {t("用于隔离 Worktree 中的编码实现、单测修复与高频执行 Worker")}
                  </p>
                </div>
              </div>
              <span className="inline-flex max-w-[380px] items-center gap-1.5 font-mono text-xs text-muted-foreground tabular-nums">
                <StatusDot
                  tone={workerSlot.kind === "auto" ? "muted" : "ok"}
                  className="size-1.5"
                />
                <span className="truncate">
                  {formatModelSlotSummary(workerSlot, t("自动选择"))}
                </span>
              </span>
            </div>

            <ModelSlotPicker
              slotKey="worker"
              value={workerSlot}
              catalog={catalog}
              disabled={savingDefaults}
              onChange={(nextSlot) => void saveRoleSlot("worker", nextSlot)}
            />
          </div>

          {engine && (
            <>
              <Separator />
              <div className="flex flex-wrap items-center justify-between gap-3 text-xs text-muted-foreground">
                <div className="flex items-center gap-2 font-mono text-2xs">
                  <span className="text-muted-foreground">OLYMPUS_HOME:</span>
                  <span className="truncate text-foreground">{engine.olympus_home}</span>
                </div>
                <div className="flex items-center gap-3 font-mono text-xs text-foreground tabular-nums">
                  <span className="inline-flex items-center gap-1.5">
                    <Wallet className="size-3.5 text-muted-foreground" />
                    {t("总运行")} {engine.budget.total_runs}
                  </span>
                  <span className="text-muted-foreground">·</span>
                  <span>
                    {t("累计 Token")} {formatTokens(engine.budget.total_tokens)}
                  </span>
                </div>
              </div>
            </>
          )}
        </div>
      </section>

      {/* ── Smart Context Distillation & Voice-Friendly Project Routing ── */}
      <section
        id="settings-context-routing-section"
        className="flex flex-col gap-5 border-t border-border/60 pt-5"
      >
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Clock className="size-4 text-muted-foreground" />
            <h2 className="text-sm font-medium tracking-tight text-foreground">
              {t("智能上下文与项目路由")}
            </h2>
          </div>
          {savedRuntimeNotice && (
            <span className="inline-flex items-center gap-1 text-2xs font-medium text-muted-foreground">
              <StatusDot tone="ok" className="size-1.5" />
              {t("已保存")}
            </span>
          )}
        </div>

        <div className="flex flex-col gap-5">
          {/* Idle Auto-Distillation Threshold */}
          <div className="flex flex-col gap-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <div className="text-sm font-medium text-foreground">
                  {t("闲置自动提炼要点")}
                </div>
                <div className="text-xs text-muted-foreground">
                  {t("Zeus 闲置超过阈值后自动提炼本轮要点并热清脑；下次对话自动注入要点，UI 历史保持连续。")}
                </div>
              </div>
              {activeThreadId && (
                <Button
                  type="button"
                  id="settings-distill-now"
                  variant="outline"
                  size="xs"
                  disabled={distillingNow}
                  onClick={() => void handleDistillNow()}
                >
                  <Sparkles className="size-3 text-muted-foreground" />
                  <span>{distillingNow ? t("提炼中…") : t("立即提炼当前对话")}</span>
                </Button>
              )}
            </div>

            <div
              className="grid grid-cols-5 gap-2"
              role="radiogroup"
              aria-label={t("闲置自动提炼要点")}
            >
              {IDLE_DISTILL_OPTIONS.map((opt) => {
                const active = runtimeCfg.idle_distill_minutes === opt.minutes;
                return (
                  <button
                    key={opt.minutes}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    data-settings-idle-minutes={opt.minutes}
                    disabled={savingRuntime}
                    className={cn(
                      "flex cursor-pointer flex-col items-center justify-center rounded-lg border px-2 py-2 text-center text-xs font-medium transition-colors",
                      active
                        ? "border-foreground/45 bg-secondary/50 text-foreground"
                        : "border-border/70 bg-transparent text-muted-foreground hover:border-border hover:text-foreground",
                    )}
                    onClick={() => void patchRuntime({ idle_distill_minutes: opt.minutes })}
                  >
                    <span>{t(opt.label)}</span>
                  </button>
                );
              })}
            </div>

            {distillFeedback && (
              <p className="m-0 rounded-md bg-secondary/45 px-3 py-2 text-xs text-foreground">
                {distillFeedback}
              </p>
            )}
          </div>

          <Separator />

          {/* Auto-Pull Right Project Q&A Drawer */}
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-1.5 text-sm font-medium text-foreground">
                <PanelRightOpen className="size-3.5 text-muted-foreground" />
                <span>{t("同项目历史问答自动侧拉")}</span>
              </div>
              <div className="text-xs text-muted-foreground">
                {t("当新需求归属到之前被其他项目淹没的项目时，自动在右侧拉出该项目前序问答。")}
              </div>
            </div>
            <button
              type="button"
              id="settings-auto-pull-drawer"
              role="switch"
              aria-checked={runtimeCfg.auto_pull_project_drawer}
              disabled={savingRuntime}
              className={cn(
                "inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-md border px-2.5 text-xs font-medium transition-colors",
                runtimeCfg.auto_pull_project_drawer
                  ? "border-foreground/45 bg-secondary/60 text-foreground"
                  : "border-border/70 bg-transparent text-muted-foreground hover:border-border hover:text-foreground",
              )}
              onClick={() =>
                void patchRuntime({
                  auto_pull_project_drawer: !runtimeCfg.auto_pull_project_drawer,
                })
              }
            >
              <StatusDot
                tone={runtimeCfg.auto_pull_project_drawer ? "ok" : "muted"}
                className="size-1.5"
              />
              <span>{runtimeCfg.auto_pull_project_drawer ? t("已开启") : t("已关闭")}</span>
            </button>
          </div>

          <Separator />

          {/* Step-0 Lightweight Project Router Model */}
          <div className="flex flex-col gap-2.5">
            <div>
              <div className="text-sm font-medium text-foreground">
                {t("免 @ 项目归属路由模型")}
              </div>
              <div className="text-xs text-muted-foreground">
                {t("可选指定独立轻量模型在对话第一步判定项目归属（适合语音输入）；留空则由主模型调用 bind_project_context 自动判定。")}
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                data-settings-router-provider="auto"
                disabled={savingRuntime}
                className={cn(
                  "inline-flex h-8 cursor-pointer items-center gap-1.5 rounded-md border px-3 text-xs font-medium transition-colors",
                  !runtimeCfg.router_provider
                    ? "border-foreground/45 bg-secondary/50 text-foreground"
                    : "border-border/70 bg-transparent text-muted-foreground hover:border-border hover:text-foreground",
                )}
                onClick={() => void patchRuntime({ clear_router: true })}
              >
                <Sparkles className="size-3 text-muted-foreground" />
                <span>{t("自动（主模型工具判定）")}</span>
              </button>
              {apiProviders.map((provider) => {
                const active = runtimeCfg.router_provider === provider.id;
                const defaultModel = provider.default_model || provider.models?.[0]?.id || null;
                return (
                  <button
                    key={provider.id}
                    type="button"
                    data-settings-router-provider={provider.id}
                    disabled={savingRuntime}
                    className={cn(
                      "inline-flex h-8 cursor-pointer items-center gap-1.5 rounded-md border px-3 font-mono text-xs transition-colors",
                      active
                        ? "border-foreground/45 bg-secondary/50 text-foreground"
                        : "border-border/70 bg-transparent text-muted-foreground hover:border-border hover:text-foreground",
                    )}
                    onClick={() =>
                      void patchRuntime({
                        router_provider: provider.id,
                        router_model:
                          provider.id === runtimeCfg.router_provider
                            ? routerModelDraft.trim() || defaultModel
                            : defaultModel,
                      })
                    }
                  >
                    <StatusDot tone={provider.configured ? "ok" : "muted"} className="size-1.5" />
                    <span>{provider.id}</span>
                  </button>
                );
              })}
            </div>

            {runtimeCfg.router_provider && (
              <div className="flex items-center gap-2">
                <input
                  id="settings-router-model"
                  type="text"
                  className="h-9 flex-1 rounded-lg border border-border bg-background px-3 font-mono text-xs text-foreground outline-none placeholder:text-muted-foreground focus:border-ring focus:ring-2 focus:ring-ring/20"
                  placeholder={t("轻量路由模型 ID（如 gpt-4o-mini / deepseek-chat / gemini-flash）")}
                  value={routerModelDraft}
                  onChange={(e) => setRouterModelDraft(e.currentTarget.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      void patchRuntime({
                        router_provider: runtimeCfg.router_provider,
                        router_model: routerModelDraft.trim() || null,
                      });
                    }
                  }}
                />
                <Button
                  type="button"
                  id="settings-save-router-model"
                  variant="default"
                  size="sm"
                  disabled={savingRuntime}
                  onClick={() =>
                    void patchRuntime({
                      router_provider: runtimeCfg.router_provider,
                      router_model: routerModelDraft.trim() || null,
                    })
                  }
                >
                  {t("应用路由模型")}
                </Button>
              </div>
            )}
          </div>
        </div>
      </section>
    </div>
  );
}

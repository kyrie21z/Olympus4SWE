import { Check, Copy, ExternalLink, X } from "lucide-react";
import {
  Children,
  isValidElement,
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ComponentProps,
  type ComponentPropsWithoutRef,
  type CSSProperties,
  type ReactElement,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import ReactMarkdown, { type Components, type UrlTransform } from "react-markdown";
import rehypeHighlight from "rehype-highlight";
import remarkGfm from "remark-gfm";

import { useT } from "../i18n";
import { copyTextToClipboard, looksLikeCopyableFilePath } from "../lib/clipboard";
import { cn } from "../lib/cn";
import {
  countMediaOnlyParagraphImages,
  isExternalHref,
  safeImageSrc,
  safeUrlTransform,
  type HastLikeNode,
} from "../lib/markdownMedia";

export { safeImageSrc, safeUrlTransform };

export interface MarkdownContentProps {
  content: string;
  compact?: boolean;
  className?: string;
}

const REMARK_PLUGINS: ComponentProps<typeof ReactMarkdown>["remarkPlugins"] = [remarkGfm];
const REHYPE_PLUGINS: ComponentProps<typeof ReactMarkdown>["rehypePlugins"] = [
  [rehypeHighlight, { detect: false, ignoreMissing: true }],
];

const LANGUAGE_CLASS_RE = /\blanguage-([\w#+.-]+)/i;

interface PreviewImageState {
  src: string;
  alt: string;
  title?: string;
}

function ImageLightbox({
  image,
  onClose,
}: {
  image: PreviewImageState;
  onClose: () => void;
}) {
  const t = useT();
  const closeRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    closeRef.current?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  if (typeof document === "undefined") return null;
  const caption = image.alt || image.title || t("验货截图");

  return createPortal(
    <div
      role="dialog"
      aria-modal="true"
      aria-label={caption}
      className="fixed inset-0 z-50 flex items-center justify-center bg-background/85 p-4 backdrop-blur-sm"
      onClick={onClose}
    >
      <div
        className="flex max-h-[92vh] max-w-[94vw] flex-col overflow-hidden rounded-xl border border-border bg-card shadow-md"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between gap-3 border-b border-border/70 px-4 py-2.5">
          <span className="min-w-0 truncate text-xs font-medium text-foreground">
            {caption}
          </span>
          <div className="flex shrink-0 items-center gap-2">
            <a
              href={image.src}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1 text-xs font-medium text-muted-foreground transition-colors hover:text-foreground"
            >
              <ExternalLink className="size-3.5" />
              <span>{t("新标签页打开")}</span>
            </a>
            <button
              ref={closeRef}
              type="button"
              onClick={onClose}
              aria-label={t("关闭图片预览")}
              className="inline-flex size-7 cursor-pointer items-center justify-center rounded-md text-muted-foreground transition-[color,background-color,scale] duration-150 hover:bg-secondary hover:text-foreground motion-safe:active:scale-[0.97]"
            >
              <X className="size-4" />
            </button>
          </div>
        </div>
        <div className="flex min-h-0 flex-1 items-center justify-center overflow-auto bg-secondary/35 p-3">
          <img
            src={image.src}
            alt={image.alt}
            title={image.title}
            className="media-inner-outline max-h-[78vh] max-w-full rounded-md object-contain"
          />
        </div>
      </div>
    </div>,
    document.body,
  );
}

function pickTextAlign(style?: CSSProperties): CSSProperties | undefined {
  const align = style?.textAlign;
  if (align === "left" || align === "center" || align === "right") {
    return { textAlign: align };
  }
  return undefined;
}

function extractNodeText(node: ReactNode): string {
  if (typeof node === "string" || typeof node === "number") {
    return String(node);
  }
  if (Array.isArray(node)) {
    return node.map(extractNodeText).join("");
  }
  if (isValidElement<{ children?: ReactNode }>(node)) {
    return extractNodeText(node.props.children);
  }
  return "";
}

function CopyableInlinePath({
  rawPath,
  className,
  children,
}: {
  rawPath: string;
  className?: string;
  children: ReactNode;
}) {
  const t = useT();
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
      }
    };
  }, []);

  const handleCopy = useCallback(async () => {
    const ok = await copyTextToClipboard(rawPath);
    if (!ok) return;
    setCopied(true);
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
    }
    timerRef.current = window.setTimeout(() => {
      setCopied(false);
      timerRef.current = null;
    }, 1600);
  }, [rawPath]);

  return (
    <span className="group/path inline-flex max-w-full items-center gap-0.5 align-baseline">
      <code
        className={cn(
          "rounded-sm border border-border/70 bg-secondary/80 px-1 py-0.5 font-mono text-[0.86em] break-words [overflow-wrap:anywhere] text-foreground",
          className,
        )}
      >
        {children}
      </code>
      <button
        type="button"
        data-copy-path={rawPath}
        data-keep-visible={copied ? "true" : undefined}
        onClick={() => void handleCopy()}
        title={copied ? t("已复制路径") : t("复制路径")}
        aria-label={`${t("复制路径")}: ${rawPath}`}
        className={cn(
          "hover-reveal-opacity inline-flex size-4.5 shrink-0 cursor-pointer items-center justify-center rounded-sm transition-[opacity,scale] duration-150 motion-safe:active:scale-[0.95]",
          copied
            ? "text-success-foreground opacity-100"
            : "text-muted-foreground hover:bg-accent hover:text-foreground focus-visible:opacity-100",
        )}
      >
        {copied ? (
          <Check className="size-2.5" aria-hidden="true" />
        ) : (
          <Copy className="size-2.5" aria-hidden="true" />
        )}
      </button>
    </span>
  );
}

interface CodeBlockProps {
  language: string;
  rawCode: string;
  codeClassName?: string;
  compact?: boolean;
  children: ReactNode;
}

function CodeBlock({
  language,
  rawCode,
  codeClassName,
  compact = false,
  children,
}: CodeBlockProps) {
  const t = useT();
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<number | null>(null);
  const attemptRef = useRef(0);

  useEffect(() => {
    return () => {
      attemptRef.current += 1;
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
        timerRef.current = null;
      }
    };
  }, []);

  const handleCopy = useCallback(async () => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    const attemptId = ++attemptRef.current;
    let ok = false;
    try {
      ok = await copyTextToClipboard(rawCode);
    } catch {
      ok = false;
    }
    if (!ok || attemptId !== attemptRef.current) return;
    setCopied(true);
    timerRef.current = window.setTimeout(() => {
      if (attemptId === attemptRef.current) {
        setCopied(false);
      }
      timerRef.current = null;
    }, 1800);
  }, [rawCode]);

  return (
    <div
      data-md-code-block=""
      data-code-language={language}
      className={cn(
        "overflow-hidden rounded-xl border border-border/80 bg-[var(--md-code-bg)]",
        compact ? "my-2" : "my-3",
      )}
    >
      <div className="flex items-center justify-between gap-2 border-b border-border/70 bg-[var(--md-code-header)] px-3 py-1.5">
        <span className="truncate font-mono text-2xs font-medium tracking-wide text-muted-foreground lowercase">
          {language}
        </span>
        <button
          type="button"
          data-copy-code=""
          data-copied={copied ? "true" : undefined}
          onClick={() => void handleCopy()}
          aria-label={t("复制代码")}
          title={copied ? t("已复制") : t("复制代码")}
          className={cn(
            "inline-grid shrink-0 cursor-pointer place-items-center rounded-md px-1.5 py-0.5 text-2xs font-medium transition-[color,background-color,scale] duration-150 motion-safe:active:scale-[0.97]",
            copied
              ? "text-success-foreground"
              : "text-muted-foreground hover:bg-accent hover:text-foreground",
          )}
        >
          <span
            aria-hidden={copied ? "true" : undefined}
            className={cn(
              "inline-flex items-center justify-center gap-1 [grid-area:1/1]",
              copied && "invisible",
            )}
          >
            <Copy className="size-3 shrink-0" aria-hidden="true" />
            <span>{t("复制")}</span>
          </span>
          <span
            aria-hidden={copied ? undefined : "true"}
            aria-live="polite"
            className={cn(
              "inline-flex items-center justify-center gap-1 [grid-area:1/1]",
              !copied && "invisible",
            )}
          >
            <Check className="size-3 shrink-0" aria-hidden="true" />
            <span>{t("已复制")}</span>
          </span>
        </button>
      </div>
      <pre
        className={cn(
          "m-0 overflow-x-auto font-mono text-[var(--md-code-fg)]",
          compact ? "px-3 py-2 text-2xs leading-[1.55]" : "px-3.5 py-3 text-xs leading-[1.6]",
        )}
      >
        <code
          className={cn(
            "block w-max min-w-full bg-transparent p-0 font-mono text-inherit",
            codeClassName,
          )}
        >
          {children}
        </code>
      </pre>
    </div>
  );
}

function buildMarkdownComponents(
  compact: boolean,
  taskItemLabel: string,
  openPreviewLabel: string,
  onPreviewImage: (image: PreviewImageState) => void,
): Components {
  return {
    h1({ children }) {
      return (
        <h1
          className={cn(
            "border-b border-border/60 font-display font-medium tracking-tight text-balance text-foreground",
            compact ? "mt-3 mb-1.5 pb-1 text-sm" : "mt-5 mb-2.5 pb-1.5 text-lg leading-snug",
          )}
        >
          {children}
        </h1>
      );
    },
    h2({ children }) {
      return (
        <h2
          className={cn(
            "border-b border-border/50 font-display font-medium tracking-tight text-balance text-foreground",
            compact ? "mt-2.5 mb-1.5 pb-0.5 text-xs" : "mt-4 mb-2 pb-1 text-base leading-snug",
          )}
        >
          {children}
        </h2>
      );
    },
    h3({ children }) {
      return (
        <h3
          className={cn(
            "font-display font-medium tracking-tight text-balance text-foreground",
            compact ? "mt-2 mb-1 text-xs" : "mt-3.5 mb-1.5 text-[0.9375rem] leading-snug",
          )}
        >
          {children}
        </h3>
      );
    },
    h4({ children }) {
      return (
        <h4
          className={cn(
            "font-medium text-foreground",
            compact ? "mt-2 mb-1 text-2xs" : "mt-3 mb-1 text-sm leading-snug",
          )}
        >
          {children}
        </h4>
      );
    },
    h5({ children }) {
      return (
        <h5 className="mt-2.5 mb-1 text-xs font-medium tracking-wide text-foreground/90">
          {children}
        </h5>
      );
    },
    h6({ children }) {
      return (
        <h6 className="mt-2.5 mb-1 text-xs font-medium tracking-wide text-muted-foreground">
          {children}
        </h6>
      );
    },
    p({ children, node }) {
      const imageCount = countMediaOnlyParagraphImages(node as HastLikeNode | undefined);
      if (imageCount > 0) {
        const items = Children.toArray(children).filter((child) => {
          if (typeof child === "string") return child.trim().length > 0;
          if (isValidElement(child) && child.type === "br") return false;
          return true;
        });
        if (imageCount >= 2) {
          return (
            <div
              className={cn(
                "zeus-md-media-grid grid min-w-0 max-w-full grid-cols-1 gap-2 sm:grid-cols-2",
                compact ? "my-2" : "my-3",
              )}
            >
              {items}
            </div>
          );
        }
        return (
          <div
            className={cn(
              "zeus-md-media-single min-w-0 max-w-full",
              compact ? "my-2" : "my-3",
            )}
          >
            {items}
          </div>
        );
      }
      return <p className={cn("leading-relaxed", compact ? "my-1.5" : "my-2")}>{children}</p>;
    },
    hr() {
      return <hr className={cn("border-0 border-t border-border/75", compact ? "my-2.5" : "my-4")} />;
    },
    blockquote({ children }) {
      return (
        <blockquote
          className={cn(
            "rounded-r-lg border-l-[3px] border-primary/55 bg-secondary/45 text-foreground/85 [&>p:first-child]:mt-0 [&>p:last-child]:mb-0 [&>p]:my-1",
            compact ? "my-2 px-2.5 py-1.5" : "my-3 px-3.5 py-2",
          )}
        >
          {children}
        </blockquote>
      );
    },
    ul({ children, className }) {
      const isTaskList = typeof className === "string" && className.includes("contains-task-list");
      return (
        <ul
          className={cn(
            compact ? "my-1.5 space-y-0.5" : "my-2 space-y-1",
            isTaskList
              ? "list-none pl-0.5"
              : "list-disc pl-5 [&_ol]:my-1 [&_ul]:my-1 [&_ul]:list-[circle] [&_ul_ul]:list-[square]",
          )}
        >
          {children}
        </ul>
      );
    },
    ol({ children, className, start }) {
      const isTaskList = typeof className === "string" && className.includes("contains-task-list");
      return (
        <ol
          start={start}
          className={cn(
            compact ? "my-1.5 space-y-0.5" : "my-2 space-y-1",
            isTaskList ? "list-none pl-0.5" : "list-decimal pl-5 [&_ol]:my-1 [&_ul]:my-1",
          )}
        >
          {children}
        </ol>
      );
    },
    li({ children, className }) {
      const isTaskItem = typeof className === "string" && className.includes("task-list-item");
      return (
        <li
          className={cn(
            "leading-relaxed marker:text-muted-foreground/80 [&>p:first-child]:mt-0 [&>p:last-child]:mb-0 [&>p]:my-1",
            isTaskItem && "list-none",
          )}
        >
          {children}
        </li>
      );
    },
    input(props: ComponentPropsWithoutRef<"input">) {
      if (props.type === "checkbox") {
        return (
          <input
            type="checkbox"
            checked={Boolean(props.checked)}
            readOnly
            disabled
            aria-label={props["aria-label"] ?? taskItemLabel}
            className="mr-2 inline-block size-3.5 align-[-2px] rounded border-border accent-primary opacity-90"
          />
        );
      }
      return null;
    },
    a({ href, children }) {
      const safeHref = typeof href === "string" ? safeUrlTransform(href) : "";
      if (!safeHref) {
        return <span className="text-muted-foreground underline decoration-dotted">{children}</span>;
      }
      const external = isExternalHref(safeHref);
      return (
        <a
          href={safeHref}
          target={external ? "_blank" : undefined}
          rel={external ? "noopener noreferrer" : undefined}
          className="font-medium text-primary underline decoration-primary/40 underline-offset-[3px] transition-colors hover:text-primary/85 hover:decoration-primary"
        >
          {children}
        </a>
      );
    },
    img({ src, alt, title }) {
      const safeSrc = safeImageSrc(src);
      if (!safeSrc) {
        return alt ? (
          <span className="text-xs text-muted-foreground">[{alt}]</span>
        ) : null;
      }
      const altText = (alt ?? "").trim();
      const label = altText || title || openPreviewLabel;
      return (
        <figure className="zeus-md-figure m-0 flex min-w-0 max-w-full flex-col gap-1.5">
          <button
            type="button"
            onClick={() => onPreviewImage({ src: safeSrc, alt: altText, title })}
            aria-label={`${openPreviewLabel}: ${label}`}
            className="zeus-md-image-trigger group block w-full max-w-full cursor-zoom-in overflow-hidden rounded-lg border border-border/70 bg-secondary/35 p-0 text-left transition-[border-color,scale] duration-150 hover:border-border focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring motion-safe:active:scale-[0.99]"
          >
            <img
              src={safeSrc}
              alt={altText}
              title={title}
              loading="lazy"
              className={cn(
                "zeus-md-image media-inner-outline block w-full max-w-full object-contain",
                compact ? "max-h-56" : "max-h-80",
              )}
            />
          </button>
          {altText && (
            <figcaption className="min-w-0 truncate text-xs text-muted-foreground">
              {altText}
            </figcaption>
          )}
        </figure>
      );
    },
    strong({ children }) {
      return <strong className="font-medium text-foreground">{children}</strong>;
    },
    em({ children }) {
      return <em className="italic text-foreground/95">{children}</em>;
    },
    del({ children }) {
      return <del className="text-muted-foreground line-through">{children}</del>;
    },
    code({ children, className }) {
      const isFenced = Boolean(className && (LANGUAGE_CLASS_RE.test(className) || className.includes("hljs")));
      if (!isFenced) {
        const text = extractNodeText(children).trim();
        if (looksLikeCopyableFilePath(text)) {
          return (
            <CopyableInlinePath rawPath={text} className={className}>
              {children}
            </CopyableInlinePath>
          );
        }
      }
      return (
        <code
          className={cn(
            "rounded-sm border border-border/70 bg-secondary/80 px-1 py-0.5 font-mono text-[0.86em] break-words text-foreground",
            className,
          )}
        >
          {children}
        </code>
      );
    },
    pre({ children }) {
      if (isValidElement<{ className?: string; children?: ReactNode }>(children)) {
        const codeEl = children as ReactElement<{ className?: string; children?: ReactNode }>;
        const codeClassName = typeof codeEl.props.className === "string" ? codeEl.props.className : "";
        const langMatch = LANGUAGE_CLASS_RE.exec(codeClassName);
        const language = langMatch ? langMatch[1].toLowerCase() : "text";
        const rawCode = extractNodeText(codeEl.props.children).replace(/\n$/, "");
        return (
          <CodeBlock
            language={language}
            rawCode={rawCode}
            codeClassName={codeClassName}
            compact={compact}
          >
            {codeEl.props.children}
          </CodeBlock>
        );
      }
      return (
        <pre className="my-3 overflow-x-auto rounded-xl border border-border/80 bg-[var(--md-code-bg)] px-3.5 py-3 font-mono text-xs leading-[1.6] text-[var(--md-code-fg)]">
          {children}
        </pre>
      );
    },
    table({ children }) {
      return (
        <div
          data-md-table-wrap=""
          className={cn(
            "w-full max-w-full overflow-x-auto rounded-xl border border-border bg-card",
            compact ? "my-2" : "my-3",
          )}
        >
          <table className="w-full border-collapse text-left text-xs">{children}</table>
        </div>
      );
    },
    thead({ children }) {
      return <thead className="border-b border-border bg-secondary/65">{children}</thead>;
    },
    tbody({ children }) {
      return <tbody className="divide-y divide-border/60">{children}</tbody>;
    },
    tr({ children }) {
      return <tr className="transition-colors hover:bg-secondary/35">{children}</tr>;
    },
    th({ children, style }) {
      return (
        <th
          style={pickTextAlign(style)}
          className="whitespace-nowrap px-3 py-2 font-medium text-foreground"
        >
          {children}
        </th>
      );
    },
    td({ children, style }) {
      return (
        <td style={pickTextAlign(style)} className="px-3 py-2 align-top text-foreground/90">
          {children}
        </td>
      );
    },
  };
}

const urlTransform: UrlTransform = (url) => safeUrlTransform(url);

export const MarkdownContent = memo(function MarkdownContent({
  content,
  compact = false,
  className,
}: MarkdownContentProps) {
  const t = useT();
  const taskItemLabel = t("任务项");
  const openPreviewLabel = t("查看大图");
  const [previewImage, setPreviewImage] = useState<PreviewImageState | null>(null);
  const handleClosePreview = useCallback(() => setPreviewImage(null), []);
  const components = useMemo(
    () => buildMarkdownComponents(compact, taskItemLabel, openPreviewLabel, setPreviewImage),
    [compact, taskItemLabel, openPreviewLabel],
  );

  return (
    <div
      className={cn(
        "zeus-markdown min-w-0 max-w-full break-words [&>*:first-child]:mt-0 [&>*:last-child]:mb-0",
        className,
      )}
    >
      <ReactMarkdown
        remarkPlugins={REMARK_PLUGINS}
        rehypePlugins={REHYPE_PLUGINS}
        urlTransform={urlTransform}
        components={components}
      >
        {content}
      </ReactMarkdown>
      {previewImage && (
        <ImageLightbox image={previewImage} onClose={handleClosePreview} />
      )}
    </div>
  );
});

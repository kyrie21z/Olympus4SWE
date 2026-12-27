import { Check, Copy } from "lucide-react";
import {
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
import ReactMarkdown, { type Components, type UrlTransform } from "react-markdown";
import rehypeHighlight from "rehype-highlight";
import remarkGfm from "remark-gfm";

import { useT } from "../i18n";
import { copyTextToClipboard, looksLikeCopyableFilePath } from "../lib/clipboard";
import { cn } from "../lib/cn";

export interface MarkdownContentProps {
  content: string;
  compact?: boolean;
  className?: string;
}

const REMARK_PLUGINS: ComponentProps<typeof ReactMarkdown>["remarkPlugins"] = [remarkGfm];
const REHYPE_PLUGINS: ComponentProps<typeof ReactMarkdown>["rehypePlugins"] = [
  [rehypeHighlight, { detect: false, ignoreMissing: true }],
];

const HTTP_URL_RE = /^https?:\/\/[^\s\\]/i;
const MAILTO_URL_RE = /^mailto:[^\s]+$/i;
const LEADING_UNSAFE_SLASH_RE = /^(?:\\|\/[\\/])/;
const SCHEME_PREFIX_RE = /^[^/?#]*:/;
const LANGUAGE_CLASS_RE = /\blanguage-([\w#+.-]+)/i;

/**
 * Strip ASCII control characters before checking URL scheme/prefix so obfuscated
 * schemes (`java\tscript:`, `https:\t//`) and backslash-relative URLs (`/\evil.com`)
 * cannot bypass the allowlist or external-link isolation.
 */
export function safeUrlTransform(url: string): string {
  const cleaned = url.replace(/[\u0000-\u001f\u007f]+/g, "").trim();
  if (!cleaned) return "";
  if (HTTP_URL_RE.test(cleaned) || MAILTO_URL_RE.test(cleaned)) {
    return cleaned;
  }
  if (LEADING_UNSAFE_SLASH_RE.test(cleaned) || SCHEME_PREFIX_RE.test(cleaned)) {
    return "";
  }
  return cleaned;
}

function isExternalHref(href: string): boolean {
  return HTTP_URL_RE.test(href);
}

function safeImageSrc(src: string | undefined): string {
  if (typeof src !== "string") return "";
  const safe = safeUrlTransform(src);
  if (!safe || MAILTO_URL_RE.test(safe)) return "";
  return safe;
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
          "rounded-sm border border-border/70 bg-secondary/80 px-1 py-0.5 font-mono text-[0.86em] break-words text-foreground",
          className,
        )}
      >
        {children}
      </code>
      <button
        type="button"
        data-copy-path={rawPath}
        onClick={() => void handleCopy()}
        title={copied ? t("已复制路径") : t("复制路径")}
        aria-label={copied ? t("已复制路径") : `${t("复制路径")}: ${rawPath}`}
        className={cn(
          "inline-flex size-4.5 shrink-0 cursor-pointer items-center justify-center rounded-sm transition-opacity duration-150 active:scale-[0.95]",
          copied
            ? "text-success-foreground opacity-100"
            : "text-muted-foreground opacity-0 hover:bg-accent hover:text-foreground focus-visible:opacity-100 group-hover/path:opacity-100",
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

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
      }
    };
  }, []);

  const handleCopy = useCallback(async () => {
    const ok = await copyTextToClipboard(rawCode);
    if (!ok) return;
    setCopied(true);
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
    }
    timerRef.current = window.setTimeout(() => {
      setCopied(false);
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
          onClick={() => void handleCopy()}
          aria-label={copied ? t("已复制") : t("复制代码")}
          className={cn(
            "inline-flex shrink-0 cursor-pointer items-center gap-1 rounded-md px-1.5 py-0.5 text-2xs font-medium transition-colors active:scale-[0.97]",
            copied
              ? "text-success-foreground"
              : "text-muted-foreground hover:bg-accent hover:text-foreground",
          )}
        >
          {copied ? (
            <>
              <Check className="size-3" aria-hidden="true" />
              <span>{t("已复制")}</span>
            </>
          ) : (
            <>
              <Copy className="size-3" aria-hidden="true" />
              <span>{t("复制")}</span>
            </>
          )}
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

function buildMarkdownComponents(compact: boolean, taskItemLabel: string): Components {
  return {
    h1({ children }) {
      return (
        <h1
          className={cn(
            "border-b border-border/60 font-display font-semibold tracking-tight text-foreground",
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
            "border-b border-border/50 font-display font-semibold tracking-tight text-foreground",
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
            "font-display font-semibold tracking-tight text-foreground",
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
            "font-semibold text-foreground",
            compact ? "mt-2 mb-1 text-2xs" : "mt-3 mb-1 text-sm leading-snug",
          )}
        >
          {children}
        </h4>
      );
    },
    h5({ children }) {
      return (
        <h5 className="mt-2.5 mb-1 text-xs font-semibold tracking-wide text-foreground/90">
          {children}
        </h5>
      );
    },
    h6({ children }) {
      return (
        <h6 className="mt-2.5 mb-1 text-xs font-semibold tracking-wide text-muted-foreground">
          {children}
        </h6>
      );
    },
    p({ children }) {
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
      return (
        <img
          src={safeSrc}
          alt={alt ?? ""}
          title={title}
          loading="lazy"
          className="my-2 max-w-full rounded-lg border border-border/70"
        />
      );
    },
    strong({ children }) {
      return <strong className="font-semibold text-foreground">{children}</strong>;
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
          className="whitespace-nowrap px-3 py-2 font-semibold text-foreground"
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
  const components = useMemo(
    () => buildMarkdownComponents(compact, taskItemLabel),
    [compact, taskItemLabel],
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
    </div>
  );
});

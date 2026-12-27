/*
 * Safe pure-React inline `code` renderer (zero dangerouslySetInnerHTML).
 */
import { Fragment } from "react";

import { cn } from "../lib/cn";
import { tokenizeInlineCode } from "../lib/inlineCode";

export interface InlineCodeTextProps {
  text: string;
  className?: string;
  codeClassName?: string;
}

export function InlineCodeText({ text, className, codeClassName }: InlineCodeTextProps) {
  const tokens = tokenizeInlineCode(text);
  if (tokens.length === 0) return null;
  if (tokens.length === 1 && tokens[0].kind === "text") {
    return className ? <span className={className}>{tokens[0].value}</span> : <>{tokens[0].value}</>;
  }

  const content = tokens.map((tok, idx) => {
    if (tok.kind !== "code") {
      return <Fragment key={idx}>{tok.value}</Fragment>;
    }
    const keepTogether = tok.value.length <= 22 && !tok.value.includes("/");
    return (
      <code
        key={idx}
        className={cn(
          "mx-0.5 inline rounded-md border border-border/65 bg-secondary/75 px-1.5 py-0.5 font-mono text-[0.88em] font-medium text-foreground [box-decoration-break:clone]",
          keepTogether ? "whitespace-nowrap" : "break-words [overflow-wrap:anywhere]",
          codeClassName,
        )}
      >
        {tok.value}
      </code>
    );
  });

  return className ? <span className={className}>{content}</span> : <>{content}</>;
}

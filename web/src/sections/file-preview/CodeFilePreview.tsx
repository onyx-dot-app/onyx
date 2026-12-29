"use client";

import { useMemo } from "react";
import { cn } from "@opal/utils";
import { useHighlightedLines } from "@/lib/codeHighlight/hooks";
import { indentJson } from "@/lib/filePreview/indentJson";

interface CodeFilePreviewProps {
  text: string;
  // A linguist language name or Shiki id; `plaintext` wraps lines
  language: string;
  // `page`: grows with its text, for a host that scrolls and frames it
  variant?: "frame" | "page";
}

/**
 * Code and data on a code background, plain text on the page background.
 * Grammars load on demand and highlight after paint; until then, and for
 * unknown languages, the text shows plain. Single-line JSON shows indented.
 * Code shows line numbers; plain text wraps instead.
 */
export function CodeFilePreview({
  text,
  language,
  variant = "frame",
}: CodeFilePreviewProps) {
  const plaintext = language === "plaintext";
  const shown = useMemo(
    () => (language === "json" ? indentJson(text) : text),
    [text, language]
  );
  const highlightedLines = useHighlightedLines(
    shown,
    plaintext ? undefined : language
  );
  const lineNumbers = useMemo(
    () =>
      plaintext
        ? null
        : Array.from(
            { length: shown.split("\n").length },
            (_, index) => index + 1
          ).join("\n"),
    [shown, plaintext]
  );

  return (
    <div
      dir="ltr"
      className={cn(
        variant === "page"
          ? "overflow-x-auto p-4"
          : "h-full overflow-auto p-4 pb-16",
        plaintext ? "bg-background-neutral-00" : "bg-background-code-01"
      )}
    >
      {lineNumbers !== null && (
        <pre
          aria-hidden
          className="float-start m-0 select-none pe-4 text-end font-mono text-xs text-text-03"
        >
          {lineNumbers}
        </pre>
      )}
      <pre
        className={cn(
          "m-0 font-mono text-xs text-text-04",
          plaintext ? "whitespace-pre-wrap wrap-break-word" : "whitespace-pre"
        )}
      >
        {highlightedLines?.source === shown ? (
          <code
            dangerouslySetInnerHTML={{
              __html: highlightedLines.lines.join("\n"),
            }}
          />
        ) : (
          <code>{shown}</code>
        )}
      </pre>
    </div>
  );
}

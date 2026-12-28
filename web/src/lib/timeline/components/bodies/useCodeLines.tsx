"use client";

import { useMemo } from "react";
import type { CodePanelLine } from "@opal/components";
import { useHighlightedLines } from "@/lib/codeHighlight/hooks";

/** Numbered rows for tool panels and file views. */
export function useCodeLines(
  code: string,
  language: string | undefined
): CodePanelLine[] {
  const html = useHighlightedLines(code, language)?.lines;
  return useMemo(
    () =>
      code.split("\n").map((line, index) => {
        const lineHtml = html?.[index];
        return {
          number: index + 1,
          content:
            lineHtml !== undefined ? (
              <span dangerouslySetInnerHTML={{ __html: lineHtml || " " }} />
            ) : (
              line
            ),
        };
      }),
    [code, html]
  );
}

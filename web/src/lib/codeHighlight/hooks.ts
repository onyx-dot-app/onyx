"use client";

import { useEffect, useState } from "react";
import useSWR from "swr";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { GrammarState } from "shiki/core";
import type { CodeHighlighter } from "@/lib/codeHighlight/highlighter";

/** Longer text shows without highlighting, which would take seconds. */
export const MAX_HIGHLIGHTED_CHARACTERS = 100_000;

/** Lines highlighted per task, so a long file never blocks input for long. */
const LINES_PER_TASK = 400;

async function fetchCodeHighlighter(
  language: string
): Promise<CodeHighlighter | null> {
  const { loadCodeHighlighter } =
    await import("@/lib/codeHighlight/highlighter");
  return loadCodeHighlighter(language);
}

/**
 * The Shiki highlighter for `language`, loaded with import() on first use.
 * Null until it loads, for an unknown language, or when `language` is
 * undefined: callers show plain text until then.
 */
export function useCodeHighlighter(
  language: string | undefined
): CodeHighlighter | null {
  const { data } = useSWR(
    language ? SWR_KEYS.codeHighlighter(language) : null,
    () => (language ? fetchCodeHighlighter(language) : null),
    {
      revalidateIfStale: false,
      revalidateOnFocus: false,
      revalidateOnReconnect: false,
      shouldRetryOnError: false,
      onError: (error: unknown) => {
        console.error("Failed to load the code highlighter", error);
      },
    }
  );
  return data ?? null;
}

interface Highlighted {
  code: string;
  highlighter: CodeHighlighter;
  lines: string[];
}

/**
 * `code` as highlighted HTML lines, or null until they are ready. The work
 * runs after paint, a slice of lines per task, so plain text shows first and
 * the page stays responsive while a long file highlights.
 */
export function useHighlightedLines(
  code: string,
  language: string | undefined
): string[] | null {
  const highlighter = useCodeHighlighter(code ? language : undefined);
  const [highlighted, setHighlighted] = useState<Highlighted | null>(null);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- timer tasks that highlight a slice of lines each, after paint
  useEffect(() => {
    if (!highlighter) return;
    const source = code.split(/\r?\n/);
    const lines: string[] = [];
    let state: GrammarState | undefined;
    let next = 0;
    let timer: ReturnType<typeof setTimeout>;
    function highlightSlice(active: CodeHighlighter) {
      try {
        const slice = active.highlight(
          source.slice(next, next + LINES_PER_TASK).join("\n"),
          state
        );
        lines.push(...slice.lines);
        state = slice.state;
      } catch (error) {
        console.error("Failed to highlight code", { language, error });
        return;
      }
      next += LINES_PER_TASK;
      if (next < source.length) {
        timer = setTimeout(() => highlightSlice(active), 0);
      } else {
        setHighlighted({ code, highlighter: active, lines });
      }
    }
    timer = setTimeout(() => highlightSlice(highlighter), 0);
    return () => clearTimeout(timer);
  }, [code, highlighter, language]);

  return highlighted?.code === code && highlighted.highlighter === highlighter
    ? highlighted.lines
    : null;
}

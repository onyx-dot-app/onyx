"use client";

import { useEffect, useState } from "react";
import type { GrammarState } from "shiki/core";
import type { CodeHighlighter } from "@/lib/codeHighlight/highlighter";

/** Longer text shows without highlighting, which would take seconds. */
export const MAX_HIGHLIGHTED_CHARACTERS = 100_000;

/** Lines highlighted per task, so a long file never blocks input for long. */
const LINES_PER_TASK = 400;

interface Loaded {
  language: string;
  highlighter: CodeHighlighter;
}

/**
 * The Shiki highlighter for `language`, loaded with import() on first use.
 * Null until it loads, for an unknown language, or when `language` is
 * undefined: callers show plain text until then.
 */
export function useCodeHighlighter(
  language: string | undefined
): CodeHighlighter | null {
  const [loaded, setLoaded] = useState<Loaded | null>(null);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- loads the shiki highlighter module for the language
  useEffect(() => {
    if (!language || loaded?.language === language) return;
    let cancelled = false;
    import("@/lib/codeHighlight/highlighter")
      .then(({ loadCodeHighlighter }) => loadCodeHighlighter(language))
      .then((highlighter) => {
        if (!cancelled && highlighter) setLoaded({ language, highlighter });
      })
      .catch((error: unknown) => {
        console.error("Failed to load the code highlighter", error);
      });
    return () => {
      cancelled = true;
    };
  }, [language, loaded]);

  return loaded && loaded.language === language ? loaded.highlighter : null;
}

interface Highlighted {
  source: string;
  highlighter: CodeHighlighter;
  lines: string[];
  state: GrammarState | undefined;
}

/**
 * Highlight complete lines after paint, yielding between slices. When a
 * stream appends lines, resume from the last completed line's grammar state.
 * While it catches up, callers can render the unprocessed suffix as text.
 */
export function useHighlightedLines(
  code: string,
  language: string | undefined,
  streaming = false
): Highlighted | null {
  const highlighter = useCodeHighlighter(
    code && code.length <= MAX_HIGHLIGHTED_CHARACTERS ? language : undefined
  );
  const end = streaming ? code.lastIndexOf("\n") : code.length;
  const source = end < 0 ? null : code.slice(0, end);
  const [highlighted, setHighlighted] = useState<Highlighted | null>(null);
  const prefix =
    highlighted &&
    highlighted.highlighter === highlighter &&
    (source === highlighted.source ||
      source?.startsWith(highlighted.source + "\n"))
      ? highlighted
      : null;

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- timer tasks that highlight a slice of lines each, after paint
  useEffect(() => {
    if (!highlighter || source === null || prefix?.source === source) return;
    const pending = (
      prefix ? source.slice(prefix.source.length + 1) : source
    ).split(/\r?\n/);
    const lines = prefix ? [...prefix.lines] : [];
    let state = prefix?.state;
    let next = 0;
    let timer: ReturnType<typeof setTimeout>;
    function highlightSlice(active: CodeHighlighter, completed: string) {
      try {
        const slice = active.highlight(
          pending.slice(next, next + LINES_PER_TASK).join("\n"),
          state
        );
        lines.push(...slice.lines);
        state = slice.state;
      } catch (error) {
        console.error("Failed to highlight code", { language, error });
        return;
      }
      next += LINES_PER_TASK;
      if (next < pending.length) {
        timer = setTimeout(() => highlightSlice(active, completed), 0);
      } else {
        setHighlighted({
          source: completed,
          highlighter: active,
          lines,
          state,
        });
      }
    }
    timer = setTimeout(() => highlightSlice(highlighter, source), 0);
    return () => clearTimeout(timer);
  }, [source, highlighter, language, prefix]);

  return prefix;
}

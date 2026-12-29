import { Fragment, type ReactNode } from "react";
import type { RichStr } from "@opal/types";
import { escapeMarkdown, markdown } from "@opal/utils";

/** What splits a query into words. */
const QUERY_WORD_SEPARATOR = /[\s\-_.]+/;

function escapeRegex(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/**
 * Where each word of `query`, or each of the given words, occurs in `text`,
 * ignoring case: sorted `[start, end)` ranges, with overlaps merged.
 */
export function matchQueryWords(
  text: string,
  query: string | readonly string[]
): [number, number][] {
  const ranges: [number, number][] = [];
  const words =
    typeof query === "string" ? query.split(QUERY_WORD_SEPARATOR) : query;
  for (const word of words) {
    if (!word) continue;
    for (const match of text.matchAll(new RegExp(escapeRegex(word), "gi")))
      ranges.push([match.index, match.index + match[0].length]);
  }
  ranges.sort((a, b) => a[0] - b[0]);
  const merged: [number, number][] = [];
  for (const [start, end] of ranges) {
    const last = merged[merged.length - 1];
    if (last && start <= last[1]) last[1] = Math.max(last[1], end);
    else merged.push([start, end]);
  }
  return merged;
}

/** `text` cut into its unmatched and matched parts, in order. */
function splitByMatches(
  text: string,
  query: string | readonly string[]
): { text: string; matched: boolean }[] {
  const parts: { text: string; matched: boolean }[] = [];
  let at = 0;
  for (const [start, end] of matchQueryWords(text, query)) {
    if (start > at) parts.push({ text: text.slice(at, start), matched: false });
    parts.push({ text: text.slice(start, end), matched: true });
    at = end;
  }
  if (at < text.length) parts.push({ text: text.slice(at), matched: false });
  return parts;
}

/**
 * `text` with each of `words` in bold, as markdown for a `Text` prop. A word
 * with a character that is not a letter, mark or digit stays plain: beside
 * punctuation, `**` can show as text.
 */
export function highlightWords(
  text: string,
  words: readonly string[]
): string | RichStr {
  const parts = splitByMatches(
    text,
    words.filter((word) => /^[\p{L}\p{M}\p{N}]+$/u.test(word))
  );
  if (!parts.some((part) => part.matched)) return text;
  return markdown(
    parts
      .map((part) =>
        part.matched
          ? `**${escapeMarkdown(part.text)}**`
          : escapeMarkdown(part.text)
      )
      .join("")
  );
}

/** `text` with each query word in a span of `className`. */
export function highlightQueryWordNodes(
  text: string,
  query: string,
  className: string
): ReactNode {
  const parts = splitByMatches(text, query);
  if (!parts.some((part) => part.matched)) return text;
  return parts.map((part, index) =>
    part.matched ? (
      <span key={index} className={className}>
        {part.text}
      </span>
    ) : (
      <Fragment key={index}>{part.text}</Fragment>
    )
  );
}

/** Lines of context to keep before and after the lines that differ. */
const CONTEXT_LINES = 1;
/** The most lines of an excerpt, not counting the cut marks. */
export const CHANGE_EXCERPT_MAX_LINES = 6;
/** A longer line is cut around the first character that differs. */
const LINE_MAX_CHARS = 160;
/** Characters to keep before the first character that differs. */
const LINE_CONTEXT_CHARS = 40;
const CUT = "…";

export interface ChangeExcerpts {
  before: string | null;
  after: string | null;
}

function commonPrefix(a: readonly string[], b: readonly string[]): number {
  let n = 0;
  while (n < a.length && n < b.length && a[n] === b[n]) n++;
  return n;
}

/** Common trailing lines that do not overlap the first `prefix` lines. */
function commonSuffix(
  a: readonly string[],
  b: readonly string[],
  prefix: number
): number {
  let n = 0;
  while (
    n < a.length - prefix &&
    n < b.length - prefix &&
    a[a.length - 1 - n] === b[b.length - 1 - n]
  )
    n++;
  return n;
}

/** 0 for equal lines, which have no place that differs. */
function firstDifferentChar(a: string, b: string): number {
  if (a === b) return 0;
  let n = 0;
  while (n < a.length && n < b.length && a[n] === b[n]) n++;
  return n;
}

/** Cuts a long line so that the character at `at` shows. */
function cutLine(line: string, at: number): string {
  if (line.length <= LINE_MAX_CHARS) return line;
  const start = Math.max(0, Math.min(at - LINE_CONTEXT_CHARS, line.length));
  const end = Math.min(line.length, start + LINE_MAX_CHARS);
  return `${start > 0 ? CUT : ""}${line.slice(start, end)}${
    end < line.length ? CUT : ""
  }`;
}

/**
 * The lines from `from` to `to` (the lines that differ) with context, at
 * most CHANGE_EXCERPT_MAX_LINES lines from the first line that differs, and
 * a cut mark where lines are left out.
 */
function excerpt(
  lines: readonly string[],
  from: number,
  to: number,
  firstLine: string,
  other: string
): string {
  const start = Math.max(0, from - CONTEXT_LINES);
  const end = Math.min(
    lines.length,
    to + CONTEXT_LINES,
    start + CHANGE_EXCERPT_MAX_LINES
  );
  const shown = lines
    .slice(start, end)
    .map((line, index) =>
      start + index === from
        ? cutLine(line, firstDifferentChar(firstLine, other))
        : cutLine(line, 0)
    );
  if (start > 0) shown.unshift(CUT);
  if (end < lines.length) shown.push(CUT);
  return shown.join("\n");
}

/**
 * Before and after texts of a change, cut so that the place where they
 * differ always shows. A text that only one side has shows from its start.
 */
export function changeExcerpts(
  before: string | null,
  after: string | null
): ChangeExcerpts {
  if (before === null || after === null) {
    const only = before ?? after;
    const text =
      only === null
        ? null
        : excerpt(only.split("\n"), 0, CHANGE_EXCERPT_MAX_LINES, "", "");
    return before === null
      ? { before: null, after: text }
      : { before: text, after: null };
  }
  const a = before.split("\n");
  const b = after.split("\n");
  const prefix = commonPrefix(a, b);
  const suffix = commonSuffix(a, b, prefix);
  // Equal texts have no place that differs: show their start.
  const same = prefix === a.length && prefix === b.length;
  const from = same ? 0 : prefix;
  const firstA = a[from] ?? "";
  const firstB = b[from] ?? "";
  return {
    before: excerpt(a, from, Math.max(from, a.length - suffix), firstA, firstB),
    after: excerpt(b, from, Math.max(from, b.length - suffix), firstB, firstA),
  };
}

import {
  BLOCK_TAGS,
  TILE_PLACEHOLDER,
  boundaryToFlatOffset,
  resolveFlatOffset,
} from "@/lib/contentEditable";

// The input shows markdown source. A mark never hides or moves a character:
// it only styles the text between its delimiters, and the delimiters stay as
// typed text. So each caret position is one offset in the text, and a
// character typed at an offset has one possible place.

const BOLD = 1;
const ITALIC = 2;
const UNDERLINE = 4;
const STRIKE = 8;
const CODE = 16;
const LINK = 32;
const DELIMITER = 64;
const LIST = 128;
// Three bits hold the heading level.
const HEADING_SHIFT = 8;
const HEADING_LEVELS = 7;
const QUOTE = 1 << 11;
// The first and the last delimiter of an inline code span. A line of a code
// fence has both.
const CODE_START = 1 << 12;
const CODE_END = 1 << 13;
const FENCE = CODE_START | CODE_END;
const TASK = 1 << 14;
const DONE = 1 << 15;
// A `{{name}}` placeholder, and one that `PlaceholderCheck` does not know.
// They sit above the 16 bits of `inlineMarks`, in the flags of `flatMarks`.
const PLACEHOLDER = 1 << 16;
const UNKNOWN_PLACEHOLDER = 1 << 17;
// The `{{` and the `}}` of a placeholder: two flags, so the `}}{{` of two
// tokens side by side stays two marks.
const PLACEHOLDER_OPEN = 1 << 18;
const PLACEHOLDER_CLOSE = 1 << 20;
// A placeholder that the prompt fills in, with no value for the caller now.
const EMPTY_PLACEHOLDER = 1 << 19;
// Whitespace, line breaks included, may pad the name, as
// `onyx/prompts/prompt_utils.py:_USER_PLACEHOLDER_RE` reads it.
// The name group is optional as a whole, so the two runs of whitespace never
// compete for the same characters: the scan stays linear.
const PLACEHOLDER_TOKEN = /\{\{\s*(?:[^{}\s]+\s*)?\}\}|\{\{[^{}\n]*\}\}/g;

/** What a `{{name}}` token, as typed, becomes: `filled` by the prompt,
 * filled but `empty` for the caller now, or `unknown` to the prompt. */
export type PlaceholderState = "filled" | "empty" | "unknown";
export type PlaceholderCheck = (token: string) => PlaceholderState;

const STYLE_NAMES: readonly (readonly [number, string])[] = [
  [BOLD, "bold"],
  [ITALIC, "italic"],
  [UNDERLINE, "underline"],
  [STRIKE, "strike"],
  [CODE, "code"],
  [LINK, "link"],
];

const HEADING = /^ {0,3}(#{1,6})[ \t]/;
const LIST_ITEM = /^([ \t]*)(?:([-*+])|(\d+)\.) /;
const QUOTE_MARK = /^ {0,3}(?:>[ \t]?)+/;
// A task box follows a list marker, or starts a line.
const TASK_BOX = /^([ \t]*)\[([ xX])\] /;
const FENCE_OPEN = /^ {0,3}(`{3,})[^`]*$/;
const FENCE_CLOSE = /^ {0,3}(`{3,})[ \t]*$/;
const LINK_SOURCE = /\[([^[\]]+)\]\(([^()\s]+)\)/y;
const LINK_SOURCES = new RegExp(LINK_SOURCE.source, "g");
const URL_START = /https?:\/\//y;
const URL_END = /[\s<>]/;
const URL_TRAILING = /[.,;:!?)\]'"*_~]+$/;

/** The text of the URL that starts at `from` in `line`, or null. The URL
 * ends at a space, at `<` or `>`, or at the `](` that ends the label that
 * holds it. A `]` that closes a `[` of the URL is part of the URL. The scan
 * stops at the end of the URL, so a long line of URLs costs one pass. */
function urlAt(line: string, from: number): string | null {
  URL_START.lastIndex = from;
  if (!URL_START.test(line)) return null;
  let open = 0;
  const schemeEnd = URL_START.lastIndex;
  let end = schemeEnd;
  for (; end < line.length; end++) {
    const char = line.charAt(end);
    if (URL_END.test(char)) break;
    if (char === "[") open++;
    else if (char === "]") {
      if (open === 0 && line[end + 1] === "(") break;
      if (open > 0) open--;
    }
  }
  // A scheme with no text after it is not a URL.
  return end > schemeEnd ? line.slice(from, end) : null;
}
const ESCAPABLE = /[\\`*_~[\]()#+\-.!]/;

/** The placeholder names of `flags`: a placeholder in a link destination is
 * also a delimiter, and keeps its status there. */
function placeholderNames(flags: number): string[] {
  if (!(flags & PLACEHOLDER)) return [];
  const names = ["placeholder"];
  if (flags & UNKNOWN_PLACEHOLDER) names.push("unknown");
  if (flags & EMPTY_PLACEHOLDER) names.push("empty");
  if (flags & PLACEHOLDER_OPEN) names.push("edge", "open");
  if (flags & PLACEHOLDER_CLOSE) names.push("edge", "close");
  return names;
}

/** The `data-md` value for one character's marks, or `""` for plain text. */
export function markName(flags: number): string {
  const level = (flags >> HEADING_SHIFT) & HEADING_LEVELS;
  const heading = level ? `h${level}` : "";
  const fence = (flags & FENCE) === FENCE;
  if (flags & DELIMITER) {
    // The delimiters of code keep its look, so one box holds the code and
    // its backticks.
    const names = ["delimiter"];
    if (flags & CODE) names.push("code");
    if (fence) names.push("fence");
    else if (flags & CODE_START) names.push("code-start");
    else if (flags & CODE_END) names.push("code-end");
    names.push(...placeholderNames(flags));
    if (heading) names.push(heading);
    return names.join(" ");
  }
  const quote = flags & QUOTE ? "quote" : "";
  if (flags & TASK) {
    const names = flags & DONE ? ["task", "done"] : ["task"];
    if (quote) names.push(quote);
    return names.join(" ");
  }
  if (flags & LIST) return quote ? "list quote" : "list";
  const names = STYLE_NAMES.filter(([bit]) => flags & bit).map(
    ([, name]) => name
  );
  names.push(...placeholderNames(flags));
  if (fence) names.push("fence");
  if (heading) names.push(heading);
  if (quote) names.push(quote);
  return names.join(" ");
}

function isSpace(char: string | undefined): boolean {
  return char === undefined || /\s/.test(char);
}

function isPunctuation(char: string | undefined): boolean {
  return (
    char !== undefined &&
    char !== TILE_PLACEHOLDER &&
    /[\p{P}\p{S}]/u.test(char)
  );
}

interface DelimiterRun {
  char: string;
  start: number;
  length: number;
  /** Delimiters used from the left, as a closer. */
  closed: number;
  /** Delimiters used from the right, as an opener. */
  opened: number;
  canOpen: boolean;
  canClose: boolean;
}

function remaining(run: DelimiterRun): number {
  return run.length - run.closed - run.opened;
}

function pairs(opener: DelimiterRun, closer: DelimiterRun): boolean {
  if (opener.char !== closer.char) return false;
  if (opener.char === "~") return true;
  // CommonMark's rule of three: `*a**b*` is one emphasis, not two.
  return !(
    (opener.canClose || closer.canOpen) &&
    (opener.length + closer.length) % 3 === 0 &&
    !(opener.length % 3 === 0 && closer.length % 3 === 0)
  );
}

function markLine(line: string, base: number, flags: Uint16Array): void {
  const set = (from: number, to: number, bits: number) => {
    for (let k = from; k < to; k++)
      flags[base + k] = (flags[base + k] ?? 0) | bits;
  };

  let i = 0;
  const quote = QUOTE_MARK.exec(line);
  if (quote) {
    set(0, line.length, QUOTE);
    set(quote[0].indexOf(">"), quote[0].length, DELIMITER);
    i = quote[0].length;
  }
  // A heading or a list item can be the content of a quote.
  const rest = line.slice(i);
  const heading = HEADING.exec(rest);
  const list = heading ? null : LIST_ITEM.exec(rest);
  if (heading) {
    const hashes = (heading[1] ?? "").length;
    const hashStart = i + heading[0].length - 1 - hashes;
    set(i, line.length, hashes << HEADING_SHIFT);
    // The space after the hashes is part of the delimiter, so a view that
    // hides delimiters does not start the heading with a space.
    set(hashStart, i + heading[0].length, DELIMITER);
    i += heading[0].length;
  } else if (list) {
    set(i + (list[1] ?? "").length, i + list[0].length - 1, LIST);
    i += list[0].length;
  }
  const task = heading ? null : TASK_BOX.exec(line.slice(i));
  if (task && (!list || !task[1])) {
    const box = i + (task[1] ?? "").length;
    set(box, box + 3, task[2] === " " ? TASK : TASK | DONE);
    i += task[0].length;
  }
  const contentStart = i;

  const runs: DelimiterRun[] = [];
  let linkTailStart = -1;
  let linkTailEnd = -1;
  while (i < line.length) {
    const char = line.charAt(i);
    if (i === linkTailStart) {
      set(linkTailStart, linkTailEnd, DELIMITER);
      i = linkTailEnd;
      continue;
    }
    if (
      char === "\\" &&
      i + 1 < line.length &&
      ESCAPABLE.test(line.charAt(i + 1))
    ) {
      set(i, i + 1, DELIMITER);
      i += 2;
      continue;
    }
    if (char === "`") {
      let length = 1;
      while (line[i + length] === "`") length++;
      let close = -1;
      for (let k = i + length; k < line.length; k++) {
        if (line[k] !== "`") continue;
        let closeLength = 1;
        while (line[k + closeLength] === "`") closeLength++;
        if (closeLength === length) {
          close = k;
          break;
        }
        k += closeLength - 1;
      }
      if (close !== -1) {
        set(i, i + length, DELIMITER | CODE | CODE_START);
        set(i + length, close, CODE);
        set(close, close + length, DELIMITER | CODE | CODE_END);
        i = close + length;
        continue;
      }
      i += length;
      continue;
    }
    if (char === "[") {
      LINK_SOURCE.lastIndex = i;
      const link = LINK_SOURCE.exec(line);
      if (link) {
        set(i, i + 1, DELIMITER);
        linkTailStart = i + 1 + (link[1] ?? "").length;
        linkTailEnd = i + link[0].length;
        set(i + 1, linkTailStart, LINK);
      }
      i++;
      continue;
    }
    if (
      char === "h" &&
      (i === contentStart || !/\w/.test(line.charAt(i - 1)))
    ) {
      const raw = urlAt(line, i);
      if (raw !== null) {
        let length = raw.replace(URL_TRAILING, "").length;
        // A `)` that closes a `(` of the URL is part of the URL, as in a
        // Wikipedia title.
        let open = 0;
        for (const part of raw.slice(0, length)) {
          if (part === "(") open++;
          else if (part === ")") open--;
        }
        for (; open > 0 && raw[length] === ")"; open--) length++;
        // A URL in a link's label ends with the label, not in its target.
        if (i < linkTailStart) length = Math.min(length, linkTailStart - i);
        set(i, i + length, LINK);
        i += length;
        continue;
      }
    }
    if (char === "*" || char === "_" || char === "~") {
      let length = 1;
      while (line[i + length] === char) length++;
      const previous = i > contentStart ? line[i - 1] : undefined;
      const next = line[i + length];
      const left =
        !isSpace(next) &&
        (!isPunctuation(next) || isSpace(previous) || isPunctuation(previous));
      const right =
        !isSpace(previous) &&
        (!isPunctuation(previous) || isSpace(next) || isPunctuation(next));
      // `_` inside a word is text, so snake_case names stay plain.
      const word = char === "_";
      if (char !== "~" || length === 2) {
        runs.push({
          char,
          start: i,
          length,
          closed: 0,
          opened: 0,
          canOpen: left && (!word || !right || isPunctuation(previous)),
          canClose: right && (!word || !left || isPunctuation(next)),
        });
      }
      i += length;
      continue;
    }
    i++;
  }

  const openers: DelimiterRun[] = [];
  // For each kind of closer, the openers below this index do not pair with
  // it, so a later closer of that kind does not scan them again. Without it,
  // a line of many unmatched marks costs the square of their count.
  const searched = new Map<string, number>();
  for (const closer of runs) {
    // All that `pairs` reads from a closer.
    const kind = `${closer.char}${closer.length % 3}${closer.canOpen}`;
    while (closer.canClose && remaining(closer) > 0) {
      const bottom = searched.get(kind) ?? 0;
      let index = openers.length - 1;
      let opener = index >= bottom ? openers[index] : undefined;
      while (opener && !pairs(opener, closer)) {
        opener = --index >= bottom ? openers[index] : undefined;
      }
      if (!opener) {
        searched.set(kind, openers.length);
        break;
      }
      const size =
        closer.char === "~" ||
        (remaining(opener) >= 2 && remaining(closer) >= 2)
          ? 2
          : 1;
      const openEnd = opener.start + opener.length - opener.opened;
      const closeStart = closer.start + closer.closed;
      let style = ITALIC;
      if (closer.char === "~") style = STRIKE;
      else if (size === 2) style = closer.char === "_" ? UNDERLINE : BOLD;
      set(openEnd - size, openEnd, DELIMITER);
      set(openEnd, closeStart, style);
      set(closeStart, closeStart + size, DELIMITER);
      opener.opened += size;
      closer.closed += size;
      openers.length = remaining(opener) > 0 ? index + 1 : index;
      // The openers pushed from here on are new to every kind of closer.
      for (const [key, value] of searched) {
        if (value > openers.length) searched.set(key, openers.length);
      }
    }
    if (closer.canOpen && remaining(closer) > 0) openers.push(closer);
  }
}

/** The marks of each UTF-16 unit of `text`. Read one with `markName`. */
export function inlineMarks(text: string): Uint16Array {
  const flags = new Uint16Array(text.length);
  let offset = 0;
  const lines = text.split("\n").map((line) => {
    const start = offset;
    offset += line.length + 1;
    return { line, start, end: start + line.length };
  });
  for (let n = 0; n < lines.length; n++) {
    const current = lines[n];
    if (!current) continue;
    const fence = FENCE_OPEN.exec(current.line)?.[1];
    if (fence) {
      const closeIndex = lines.findIndex(({ line }, m) => {
        const ticks = m > n ? FENCE_CLOSE.exec(line)?.[1] : undefined;
        return !!ticks && ticks.length >= fence.length;
      });
      const close = lines[closeIndex];
      if (close) {
        flags.fill(DELIMITER | CODE | FENCE, current.start, current.end);
        for (const inner of lines.slice(n + 1, closeIndex)) {
          flags.fill(CODE | FENCE, inner.start, inner.end);
        }
        flags.fill(DELIMITER | CODE | FENCE, close.start, close.end);
        n = closeIndex;
        continue;
      }
    }
    markLine(current.line, current.start, flags);
  }
  return flags;
}

/** The first offset and the end offset of the link text that holds `offset`:
 * a whole bare URL, or a whole label. Marks inside it do not end it. */
export function linkRun(
  flags: Uint16Array | Uint32Array,
  offset: number
): [number, number] {
  const linked = (at: number) => {
    const bits = flags[at] ?? 0;
    return (bits & LINK) !== 0 && !(bits & DELIMITER);
  };
  let start = offset;
  let end = offset;
  while (start > 0 && linked(start - 1)) start--;
  while (linked(end)) end++;
  return [start, end];
}

export type ListBreak =
  | { kind: "continue"; marker: string }
  | { kind: "exit"; length: number };

/** What a line break does at `column` of `line`: start the next list item,
 * leave the list from an empty item, or null for a plain break. An ordered
 * list starts at any number, and the next item of a task list is not done. */
export function listBreak(line: string, column: number): ListBreak | null {
  // A list in a quote stays in the quote.
  const quote = QUOTE_MARK.exec(line)?.[0] ?? "";
  const rest = line.slice(quote.length);
  const item = LIST_ITEM.exec(rest);
  const task = TASK_BOX.exec(rest.slice(item?.[0].length ?? 0));
  const box = task && (!item || !task[1]) ? task[0] : "";
  if (!item && !box) return null;
  const length = quote.length + (item?.[0].length ?? 0) + box.length;
  if (column < length) return null;
  if (line.slice(length).trim() === "") {
    return { kind: "exit", length: line.length };
  }
  let marker = task?.[1] ?? "";
  if (item) {
    const [, indent, bullet, number] = item;
    marker = `${indent}${bullet ?? `${Number(number) + 1}.`} `;
  }
  return {
    kind: "continue",
    marker: `${quote}${marker}${box ? "[ ] " : ""}`,
  };
}

const MARK_ATTRIBUTE = "data-md";

function isMarkSpan(element: Element): boolean {
  return (
    element.tagName === "SPAN" &&
    !!element.getAttribute(MARK_ATTRIBUTE) &&
    !element.hasAttribute("style") &&
    element.childNodes.length === 1 &&
    element.firstChild?.nodeType === Node.TEXT_NODE
  );
}

interface FlatText {
  /** One unit per character, `\n` per `<br>` and one placeholder per tile:
   * the units of `boundaryToFlatOffset`. */
  text: string;
  nodes: { node: Text; start: number }[];
  /** Offsets where a block element starts a line with no unit of its own. */
  breaks: number[];
  /** The block element of each of `breaks`. */
  blocks: Element[];
  /** Inline elements that are not ours, such as the `<b>` or styled `<span>`
   * a browser adds when it merges lines. */
  strays: Element[];
}

function flatten(root: HTMLElement): FlatText {
  const flat: FlatText = {
    text: "",
    nodes: [],
    breaks: [],
    blocks: [],
    strays: [],
  };
  function walk(parent: Node) {
    parent.childNodes.forEach((child, index) => {
      if (child.nodeType === Node.TEXT_NODE) {
        flat.nodes.push({ node: child as Text, start: flat.text.length });
        flat.text += child.textContent ?? "";
        return;
      }
      if (child.nodeType !== Node.ELEMENT_NODE) return;
      const element = child as Element;
      if (element.hasAttribute("data-rich-tile")) {
        flat.text += TILE_PLACEHOLDER;
      } else if (element.tagName === "BR") {
        flat.text += "\n";
      } else {
        if (BLOCK_TAGS.has(element.tagName)) {
          if (index > 0) {
            flat.breaks.push(flat.text.length);
            flat.blocks.push(element);
          }
        } else if (!isMarkSpan(element)) {
          flat.strays.push(element);
        }
        walk(element);
      }
    });
  }
  walk(root);
  return flat;
}

interface FlatLine {
  start: number;
  end: number;
}

/** The lines of the text: a `\n` or a block element ends one. */
function flatLines({ text, breaks }: FlatText): FlatLine[] {
  const blocks = new Set(breaks);
  const lines: FlatLine[] = [];
  let start = 0;
  for (let k = 0; k <= text.length; k++) {
    if (blocks.has(k) && k > start) {
      lines.push({ start, end: k });
      start = k;
    }
    if (k === text.length || text[k] === "\n") {
      lines.push({ start, end: k });
      start = k + 1;
    }
  }
  return lines;
}

/** The index of the line that holds `offset`. An offset between two lines
 * of block elements is at the start of the second. */
function lineIndexAt(lines: FlatLine[], offset: number): number {
  let index = 0;
  while ((lines[index + 1]?.start ?? Infinity) <= offset) index++;
  return index;
}

/** The index of the line that holds the start of the selection. An offset
 * between two lines of block elements is the end of the first and the start
 * of the second: the place of the selection in the page says which. */
function selectionLineIndex(
  flat: FlatText,
  lines: FlatLine[],
  offset: number
): number {
  const index = lineIndexAt(lines, offset);
  if (!flat.breaks.includes(offset) || lines[index - 1]?.end !== offset) {
    return index;
  }
  return startsInBlockAt(flat, offset) ? index : index - 1;
}

/** Marks each `{{name}}` token of `text` in `flags`. */
function markPlaceholders(
  text: string,
  flags: Uint32Array,
  check: PlaceholderCheck
): void {
  for (const match of text.matchAll(PLACEHOLDER_TOKEN)) {
    const state = check(match[0]);
    const bits =
      PLACEHOLDER |
      (state === "unknown" ? UNKNOWN_PLACEHOLDER : 0) |
      (state === "empty" ? EMPTY_PLACEHOLDER : 0);
    const end = match.index + match[0].length;
    for (let k = match.index; k < end; k++) {
      const edge =
        k < match.index + 2
          ? PLACEHOLDER_OPEN
          : k >= end - 2
            ? PLACEHOLDER_CLOSE
            : 0;
      flags[k] = (flags[k] ?? 0) | bits | edge;
    }
  }
}

function flatMarks(
  { text, breaks }: FlatText,
  placeholders?: PlaceholderCheck
): Uint32Array {
  const flags = new Uint32Array(text.length);
  let from = 0;
  for (const to of [...breaks, text.length]) {
    flags.set(inlineMarks(text.slice(from, to)), from);
    from = to;
  }
  if (placeholders) markPlaceholders(text, flags, placeholders);
  return flags;
}

export interface MarkRun {
  /** The `data-md` value, as `markName` gives it. */
  name: string;
  text: string;
}

/** `text` as runs of equal marks. `flags[start]` holds the marks of its
 * first character. */
export function markRuns(
  text: string,
  flags: Uint16Array | Uint32Array,
  start = 0
): MarkRun[] {
  const runs: MarkRun[] = [];
  let runStart = 0;
  for (let k = 1; k <= text.length; k++) {
    if (k < text.length && flags[start + k] === flags[start + runStart]) {
      continue;
    }
    runs.push({
      name: markName(flags[start + runStart] ?? 0),
      text: text.slice(runStart, k),
    });
    runStart = k;
  }
  return runs;
}

interface DirtyNode {
  /** The text node, or the mark span around it. */
  target: ChildNode;
  runs: MarkRun[];
}

function dirtyNodes(
  flat: FlatText,
  placeholders?: PlaceholderCheck
): DirtyNode[] {
  const flags = flatMarks(flat, placeholders);
  const dirty: DirtyNode[] = [];
  for (const { node, start } of flat.nodes) {
    const text = node.data;
    if (!text) continue;
    const runs = markRuns(text, flags, start);
    const parent = node.parentElement;
    const span = parent && isMarkSpan(parent) ? parent : null;
    const current = span?.getAttribute(MARK_ATTRIBUTE) ?? "";
    if (runs.length === 1 && runs[0]?.name === current) continue;
    dirty.push({ target: span ?? node, runs });
  }
  return dirty;
}

interface FlatSelection {
  start: number;
  end: number;
  /** The focus is at `start`: the user selected toward the start. */
  backward: boolean;
}

function selectionOffsets(root: HTMLElement): FlatSelection | null {
  const selection = window.getSelection();
  if (!selection || selection.rangeCount === 0) return null;
  const range = selection.getRangeAt(0);
  if (
    !root.contains(range.startContainer) ||
    !root.contains(range.endContainer)
  ) {
    return null;
  }
  return {
    start: boundaryToFlatOffset(root, range.startContainer, range.startOffset),
    end: boundaryToFlatOffset(root, range.endContainer, range.endOffset),
    backward:
      !range.collapsed &&
      selection.focusNode === range.startContainer &&
      selection.focusOffset === range.startOffset,
  };
}

function flatRange(root: HTMLElement, start: number, end: number): Range {
  const from = resolveFlatOffset(root, start);
  const to = end === start ? from : resolveFlatOffset(root, end);
  const range = document.createRange();
  range.setStart(from.node, from.offset);
  range.setEnd(to.node, to.offset);
  return range;
}

/** Selects `start` to `end`. A backward selection keeps its focus at
 * `start`, so the next Shift+Arrow moves the same edge as before. */
function selectOffsets(
  root: HTMLElement,
  start: number,
  end: number,
  backward = false
): void {
  const selection = window.getSelection();
  if (!selection) return;
  const range = flatRange(root, start, end);
  if (backward) {
    selection.setBaseAndExtent(
      range.endContainer,
      range.endOffset,
      range.startContainer,
      range.startOffset
    );
    return;
  }
  selection.removeAllRanges();
  selection.addRange(range);
}

/**
 * Wraps the text of each mark in `root` in a `<span data-md>`, and removes
 * the wrappers that no longer match. The text does not change, so the caret
 * keeps its offset. A DOM that is already correct is left alone. With
 * `placeholders`, each `{{name}}` token is marked `placeholder`, and also
 * `unknown` when the check does not know it.
 */
export function decorateMarks(
  root: HTMLElement,
  placeholders?: PlaceholderCheck
): void {
  let flat = flatten(root);
  let dirty = dirtyNodes(flat, placeholders);
  if (!flat.strays.length && !dirty.length) return;

  const selection = selectionOffsets(root);
  if (flat.strays.length) {
    for (const stray of flat.strays) stray.replaceWith(...stray.childNodes);
    flat = flatten(root);
    dirty = dirtyNodes(flat, placeholders);
  }
  for (const { target, runs } of dirty) {
    const fragment = document.createDocumentFragment();
    for (const run of runs) {
      if (!run.name) {
        fragment.append(run.text);
        continue;
      }
      const span = document.createElement("span");
      span.setAttribute(MARK_ATTRIBUTE, run.name);
      span.textContent = run.text;
      fragment.append(span);
    }
    target.replaceWith(fragment);
  }
  root.normalize();
  if (selection) {
    selectOffsets(root, selection.start, selection.end, selection.backward);
  }
}

function insertFlat(root: HTMLElement, offset: number, text: string): void {
  flatRange(root, offset, offset).insertNode(document.createTextNode(text));
}

/** Inserts `text` at `offset`, before the first text of the line. A line
 * that a block element starts has the offset of the end of the block before
 * it, and `insertFlat` puts the text there. */
function insertAtLineStart(
  root: HTMLElement,
  flat: FlatText,
  offset: number,
  text: string
): void {
  const first = flat.breaks.includes(offset)
    ? flat.nodes.findLast(({ start }) => start === offset)?.node
    : undefined;
  if (first) first.before(text);
  else insertFlat(root, offset, text);
}

/** The selection starts in the block element that starts a line at
 * `offset`, and not at the end of the block before it. */
function startsInBlockAt(flat: FlatText, offset: number): boolean {
  const selection = window.getSelection();
  if (!selection?.rangeCount) return false;
  const start = selection.getRangeAt(0).startContainer;
  // An empty block element has the offset of the block after it.
  return flat.blocks.some(
    (block, index) => flat.breaks[index] === offset && block.contains(start)
  );
}

/** The block element of `root` that holds `node`, or `root`. */
function blockOf(root: HTMLElement, node: Node): Element {
  let element = node instanceof Element ? node : node.parentElement;
  while (element && element !== root) {
    if (BLOCK_TAGS.has(element.tagName)) return element;
    element = element.parentElement;
  }
  return root;
}

function runLength(text: string, from: number, step: 1 | -1, char: string) {
  let length = 0;
  for (let k = from; text[k] === char; k += step) length++;
  return length;
}

/**
 * Puts `delimiter` around the selection, or removes the pair that is around
 * it. With a caret, it inserts an empty pair around the caret. Returns false
 * when the selection is not in `root`.
 */
export function toggleMark(root: HTMLElement, delimiter: string): boolean {
  const selection = selectionOffsets(root);
  if (!selection) return false;
  const flat = flatten(root);
  const { text } = flat;
  let { start, end } = selection;
  const { backward } = selection;
  // Text after the start of a selection is in the line that starts there.
  // A caret is in the line that holds it.
  const atLineStart = start < end || startsInBlockAt(flat, start);
  // A delimiter beside a space does not open or close a mark.
  while (start < end && /\s/.test(text.charAt(start))) start++;
  while (end > start && /\s/.test(text.charAt(end - 1))) end--;

  const size = delimiter.length;
  const char = delimiter.charAt(0);
  const before = runLength(text, start - 1, -1, char);
  const after = runLength(text, end, 1, char);
  // One `*` of a `**` pair belongs to bold, not to italic.
  const sharesBold =
    size === 1 && char === "*" && (before === 2 || after === 2);
  if (before >= size && after >= size && !sharesBold) {
    flatRange(root, end, end + size).deleteContents();
    flatRange(root, start - size, start).deleteContents();
    selectOffsets(root, start - size, end - size, backward);
    return true;
  }
  // The same rule for a selection that holds its delimiters: `**word**` is
  // bold, with no italic pair to remove.
  const holdsBold =
    size === 1 &&
    char === "*" &&
    (runLength(text, start, 1, char) === 2 ||
      runLength(text, end - 1, -1, char) === 2);
  if (
    end - start >= 2 * size &&
    !holdsBold &&
    text.startsWith(delimiter, start) &&
    text.startsWith(delimiter, end - size)
  ) {
    flatRange(root, end - size, end).deleteContents();
    flatRange(root, start, start + size).deleteContents();
    selectOffsets(root, start, end - 2 * size, backward);
    return true;
  }
  if (atLineStart) {
    if (start === end) insertAtLineStart(root, flat, end, delimiter);
    else insertFlat(root, end, delimiter);
    insertAtLineStart(root, flat, start, delimiter);
  } else {
    insertFlat(root, end, delimiter);
    insertFlat(root, start, delimiter);
  }
  selectOffsets(root, start + size, end + size, backward);
  return true;
}

interface ShiftedMarker {
  /** The indent and the marker of the item at its new level. */
  marker: string;
  /** Where the indent starts in the line: after the marks of a quote. */
  at: number;
  /** The length of the indent and the marker that it replaces. */
  length: number;
}

/** The list item of `line`, and the quote marks before it. */
function readItem(
  line: string
): { quote: string; item: RegExpExecArray } | null {
  const quote = QUOTE_MARK.exec(line)?.[0] ?? "";
  const item = LIST_ITEM.exec(line.slice(quote.length));
  return item ? { quote, item } : null;
}

/** The marker of the list item on line `index`, one level in or out. An item
 * goes in below the item before it, and out to the level of its parent. An
 * ordered item takes the next number of its new level. Null when the line
 * has no such level. A list in a quote is the lines with the same quote
 * marks. */
function shiftedMarker(
  text: string,
  lines: FlatLine[],
  index: number,
  outdent: boolean
): ShiftedMarker | null {
  const own = lines[index];
  const { quote, item } =
    (own && readItem(text.slice(own.start, own.end))) || {};
  if (quote === undefined || !item) return null;
  const read = (k: number) => {
    const line = lines[k];
    const above = line ? readItem(text.slice(line.start, line.end)) : null;
    return above?.quote === quote ? above.item : null;
  };
  const indent = (item[1] ?? "").length;
  let level = -1;
  let number = 1;
  if (outdent) {
    if (!indent) return null;
    level = 0;
    for (let k = index - 1; k >= 0; k--) {
      const above = read(k);
      if (!above) break;
      if ((above[1] ?? "").length >= indent) continue;
      level = (above[1] ?? "").length;
      if (above[3] !== undefined) number = Number(above[3]) + 1;
      break;
    }
  } else {
    // The items below the item before this one, nearest first.
    const deeper: RegExpExecArray[] = [];
    for (let k = index - 1; k >= 0 && level < 0; k--) {
      const above = read(k);
      const width = (above?.[1] ?? "").length;
      if (!above || width < indent) return null;
      if (width > indent) {
        deeper.push(above);
        continue;
      }
      level = above[0].length;
      const last = deeper.find((entry) => (entry[1] ?? "").length === level);
      if (last?.[3] !== undefined) number = Number(last[3]) + 1;
    }
    if (level < 0) return null;
  }
  const mark = item[3] !== undefined ? `${number}.` : item[2];
  return {
    marker: `${" ".repeat(level)}${mark} `,
    at: quote.length,
    length: item[0].length,
  };
}

function replaceMarker(
  root: HTMLElement,
  flat: FlatText,
  lineStart: number,
  { marker, at, length }: ShiftedMarker,
  selection: FlatSelection
): void {
  const old = lineStart + at;
  insertAtLineStart(root, flat, old, marker);
  const from = old + marker.length;
  flatRange(root, from, from + length).deleteContents();
  // An offset in the old marker goes to the end of the new one.
  const move = (offset: number) => {
    if (offset < old) return offset;
    return offset - old < length ? from : offset + marker.length - length;
  };
  selectOffsets(
    root,
    move(selection.start),
    move(selection.end),
    selection.backward
  );
}

/**
 * Moves the list item of the selection one level in, or one level out.
 * Returns "kept" when the item has no such level, and null when the
 * selection is not in one list item. Both change nothing.
 */
export function indentListLine(
  root: HTMLElement,
  outdent: boolean
): "moved" | "kept" | null {
  const selection = selectionOffsets(root);
  if (!selection) return null;
  const flat = flatten(root);
  const lines = flatLines(flat);
  const index = selectionLineIndex(flat, lines, selection.start);
  const line = lines[index];
  if (!line || selection.end > line.end) return null;
  if ((flatMarks(flat)[line.start] ?? 0) & CODE) return null;
  if (!readItem(flat.text.slice(line.start, line.end))) return null;
  const shifted = shiftedMarker(flat.text, lines, index, outdent);
  if (!shifted) return "kept";
  replaceMarker(root, flat, line.start, shifted, selection);
  return "moved";
}

export interface LinkLabel {
  /** The label's first and last offsets in the text, without its brackets. */
  start: number;
  end: number;
  href: string;
}

/** The `[label](target)` links of `text` that `flags` reads as links. An
 * escaped `\[` or a label across lines is text. */
export function linkLabels(
  text: string,
  flags: Uint16Array | Uint32Array
): LinkLabel[] {
  return Array.from(text.matchAll(LINK_SOURCES))
    .filter((match) => (flags[match.index] ?? 0) & DELIMITER)
    .map((match) => ({
      start: match.index + 1,
      end: match.index + 1 + (match[1] ?? "").length,
      href: match[2] ?? "",
    }));
}

/** A task box of the input, and its place in the frame that draws a check
 * box over it. */
export interface TaskBox {
  element: HTMLElement;
  done: boolean;
  /** The text of the task: the rest of its line. */
  label: string;
  /** The box is in the selected text of the input. */
  selected: boolean;
  /** From the top of the frame's content to the check box, in pixels. */
  top: number;
  /** From the left of the frame's content to the check box, in pixels. */
  left: number;
}

/** The task boxes of `root`, in text order. `frame` is the scroll container
 * of `root`. */
export function readTaskBoxes(
  root: HTMLElement,
  frame: HTMLElement
): TaskBox[] {
  const elements = root.querySelectorAll<HTMLElement>(
    `[${MARK_ATTRIBUTE}~="task"]`
  );
  if (!elements.length) return [];
  const origin = frame.getBoundingClientRect();
  // The check box is 1rem wide and high, in the middle of the text.
  const size = parseFloat(getComputedStyle(document.documentElement).fontSize);
  const flat = flatten(root);
  // The rest of the line of each box. A line ends at a line break or at a
  // block element.
  const labels = new Map<Element, string>();
  for (const { node, start } of flat.nodes) {
    const element = node.parentElement;
    if (!element?.matches(`[${MARK_ATTRIBUTE}~="task"]`)) continue;
    const from = start + node.length;
    const lineBreak = flat.text.indexOf("\n", from);
    const end = Math.min(
      lineBreak === -1 ? flat.text.length : lineBreak,
      flat.breaks.find((at) => at >= from) ?? flat.text.length
    );
    // The text as the page shows it: a tile gives its own text, which the
    // flat text does not hold.
    labels.set(element, flatRange(root, from, end).toString().trim());
  }
  return Array.from(elements, (element) => {
    const rect = element.getBoundingClientRect();
    return {
      element,
      done: element.matches(`[${MARK_ATTRIBUTE}~="done"]`),
      label: labels.get(element) ?? "",
      selected: false,
      top:
        rect.top +
        (rect.height - size) / 2 -
        origin.top -
        frame.clientTop +
        frame.scrollTop,
      left:
        rect.left +
        (rect.width - size) / 2 -
        origin.left -
        frame.clientLeft +
        frame.scrollLeft,
    };
  });
}

/** Whether two lists hold the same task boxes at the same places. */
export function sameTaskBoxes(a: TaskBox[], b: TaskBox[]): boolean {
  return (
    a.length === b.length &&
    a.every(
      (box, index) =>
        box.element === b[index]?.element &&
        box.done === b[index]?.done &&
        box.label === b[index]?.label &&
        box.selected === b[index]?.selected &&
        box.top === b[index]?.top &&
        box.left === b[index]?.left
    )
  );
}

/** Checks or clears a task box: changes the character between its brackets.
 * The caller marks the text again. */
export function toggleTaskBox(box: HTMLElement): void {
  const text = box.firstChild;
  if (!(text instanceof Text) || text.length !== 3) return;
  text.replaceData(1, 1, text.data.charAt(1) === " " ? "x" : " ");
}

interface TaskUnit {
  element: Element;
  start: number;
  end: number;
}

/** Each task box of `root` with the space after it, as flat offsets. The
 * caret has no place in a unit: the user sees one check box there. */
function taskUnits(root: HTMLElement): TaskUnit[] {
  const { text, nodes } = flatten(root);
  return nodes.flatMap(({ node, start }): TaskUnit[] => {
    const element = node.parentElement;
    if (!element?.matches(`[${MARK_ATTRIBUTE}~="task"]`)) return [];
    const end = start + node.length;
    return [{ element, start, end: text[end] === " " ? end + 1 : end }];
  });
}

/** The task boxes of `root` that are in its selected text. */
export function selectedTaskBoxes(root: HTMLElement): Set<Element> {
  const selected = new Set<Element>();
  if (!root.querySelector(`[${MARK_ATTRIBUTE}~="task"]`)) return selected;
  const selection = selectionOffsets(root);
  if (!selection || selection.start === selection.end) return selected;
  for (const { element, start, end } of taskUnits(root)) {
    if (selection.start < end && selection.end > start) selected.add(element);
  }
  return selected;
}

/**
 * Moves the selection out of a task box, so the caret steps over the box as
 * one unit. `previous` is the offset of the focus before it moved: the focus
 * goes on to the far edge of the box. Returns the offset of the focus, or
 * null when the selection is not in `root` or `root` has no task box.
 */
export function leaveTaskBoxes(
  root: HTMLElement,
  previous: number | null
): number | null {
  if (!root.querySelector(`[${MARK_ATTRIBUTE}~="task"]`)) return null;
  const selection = selectionOffsets(root);
  if (!selection) return null;
  const units = taskUnits(root);
  const leave = (offset: number, from: number | null) => {
    const unit = units.find(({ start, end }) => offset > start && offset < end);
    if (!unit) return offset;
    if (from !== null && from <= unit.start) return unit.end;
    if (from !== null && from >= unit.end) return unit.start;
    return offset - unit.start < unit.end - offset ? unit.start : unit.end;
  };
  const focus = selection.backward ? selection.start : selection.end;
  const anchor = selection.backward ? selection.end : selection.start;
  const nextFocus = leave(focus, previous);
  const nextAnchor = anchor === focus ? nextFocus : leave(anchor, null);
  if (nextFocus !== focus || nextAnchor !== anchor) {
    selectOffsets(
      root,
      Math.min(nextAnchor, nextFocus),
      Math.max(nextAnchor, nextFocus),
      nextFocus < nextAnchor
    );
  }
  return nextFocus;
}

/** Deletes the task box that is directly before the caret, or directly
 * after it when `forward`, with its space. Returns false when the caret is
 * not at a task box. */
export function deleteTaskBoxAtCaret(
  root: HTMLElement,
  forward: boolean
): boolean {
  const selection = selectionOffsets(root);
  if (!selection || selection.start !== selection.end) return false;
  const caret = selection.start;
  const unit = taskUnits(root).find(
    ({ start, end }) => caret === (forward ? start : end)
  );
  if (!unit) return false;
  // A place between two block elements is the end of the first and the
  // start of the second. The box is at the caret only when the two are in
  // one block. If not, the key joins the two lines, as the browser does it.
  const selected = window.getSelection();
  const container = selected?.getRangeAt(0).startContainer;
  if (!container || blockOf(root, container) !== blockOf(root, unit.element)) {
    return false;
  }
  // The range starts at the box and the caret stays where the box was. The
  // flat offset of a box that starts a block element is also the end of the
  // block before it, and that place is in a different block.
  const range = flatRange(root, unit.start, unit.end);
  range.setStartBefore(unit.element);
  range.deleteContents();
  range.collapse(true);
  selected.removeAllRanges();
  selected.addRange(range);
  return true;
}

/** The `http(s)` target of the link that holds `node` in `root`, or null. A
 * label's target is the URL in its parentheses. A bare URL is its own
 * target. */
export function linkTarget(
  root: HTMLElement,
  node: Node | null
): string | null {
  const element = node instanceof Element ? node : node?.parentElement;
  const span = element?.closest(`[${MARK_ATTRIBUTE}~="link"]`);
  if (!span || !root.contains(span)) return null;
  const flat = flatten(root);
  const flags = flatMarks(flat);
  const offset = boundaryToFlatOffset(root, span, 0);
  const label = linkLabels(flat.text, flags).find(
    ({ start, end }) => offset >= start && offset < end
  );
  // A bare URL can be in more than one span, so read the whole run of it.
  // A block element ends the URL, with no unit in the text.
  const [start, end] = linkRun(flags, offset);
  const from = flat.breaks.findLast((at) => at <= offset) ?? 0;
  const to = flat.breaks.find((at) => at > offset) ?? flat.text.length;
  const href = label
    ? label.href
    : flat.text.slice(Math.max(start, from), Math.min(end, to));
  // A tile in the target has no text here, so the target is not whole.
  if (href.includes(TILE_PLACEHOLDER)) return null;
  return /^https?:\/\//i.test(href) ? href : null;
}

/**
 * Handles a line break when the caret is in a list item: it starts the next
 * item, or removes the marker of an empty item. Returns false, and changes
 * nothing, for any other line.
 */
export function breakListLine(root: HTMLElement): boolean {
  const selection = selectionOffsets(root);
  if (!selection || selection.start !== selection.end) return false;
  const caret = selection.start;
  const flat = flatten(root);
  const { text } = flat;
  const lines = flatLines(flat);
  const index = selectionLineIndex(flat, lines, caret);
  const { start: lineStart, end: lineEnd } = lines[index] ?? {
    start: 0,
    end: text.length,
  };

  // A line of a code fence is code, not a list item.
  if ((flatMarks(flat)[lineStart] ?? 0) & CODE) return false;
  const result = listBreak(text.slice(lineStart, lineEnd), caret - lineStart);
  if (!result) return false;
  if (result.kind === "continue") {
    insertFlat(root, caret, `\n${result.marker}`);
    const next = caret + 1 + result.marker.length;
    selectOffsets(root, next, next);
    return true;
  }
  // An empty item of a nested list goes one level out before it leaves.
  const outer = shiftedMarker(text, lines, index, true);
  if (outer) {
    replaceMarker(root, flat, lineStart, outer, selection);
    return true;
  }
  flatRange(root, lineStart, lineStart + result.length).deleteContents();
  // The last line needs a `<br>` to keep its height once it is empty.
  if (lineStart > 0 && lineEnd === text.length) {
    root.append(document.createElement("br"));
  }
  selectOffsets(root, lineStart, lineStart);
  return true;
}

/**
 * Highlight plug-ins: the places in a viewer that one change list marks.
 * Pure rules, no React. Keys and anchors come from the server and are
 * untrusted: they are parsed strictly and only numbers leave this module.
 */
import type { FilePreviewFormat } from "@/lib/filePreview/format";
import type { LibraryFileChangeView } from "@/lib/library/types";

/** `MAX_TEXT_LINES` of `backend/onyx/library/collab/formats/text_encoding.py`. */
export const MAX_TEXT_LINES = 20_000;
/** `MAX_UNIT_CHANGES` of the server; a list that is longer is not read on. */
export const MAX_MARKS = 200;

// The server formats whose keys are `lines:<first line>+<line count>`.
const LINE_KEY_FORMATS: ReadonlySet<string> = new Set(["markdown", "text"]);
// At most 5 digits, no sign, no leading zero: anything else is not a key.
const LINES_KEY = /^lines:([1-9]\d{0,4})\+(0|[1-9]\d{0,4})$/;

export interface LinesKey {
  /** The first line; the first line of a text is 1. */
  first: number;
  /** 0: the place before `first`. */
  count: number;
}

/** A `lines:<first>+<count>` key in range, else null. */
export function parseLinesKey(key: string | null | undefined): LinesKey | null {
  if (key == null) return null;
  const match = LINES_KEY.exec(key);
  if (!match) return null;
  const first = Number(match[1]);
  const count = Number(match[2]);
  // A place can be after the last line, a range cannot.
  const end = count === 0 ? first - 1 : first + count - 1;
  if (end > MAX_TEXT_LINES) return null;
  return { first, count };
}

/** Lines of the version on screen, first and last included. */
export interface MarkedLines {
  kind: "added" | "changed";
  first: number;
  last: number;
}

/** What a change list marks in a text that a viewer renders by lines. */
export interface LineMarks {
  lines: MarkedLines[];
  /** For each removed unit, the line that came after it. */
  removedBefore: number[];
}

/** The marks for each preview format that has a plug-in. */
export interface HighlightMarks {
  markdown: LineMarks;
}

export type HighlightFormat = keyof HighlightMarks;

/** Gives the marks of a change list, or null when it marks nothing. */
export type HighlightPlugin<Marks> = (
  change: LibraryFileChangeView
) => Marks | null;

export const lineMarksOf: HighlightPlugin<LineMarks> = (change) => {
  if (!LINE_KEY_FORMATS.has(change.format_name)) return null;
  const marks: LineMarks = { lines: [], removedBefore: [] };
  for (const unit of change.changes.slice(0, MAX_MARKS)) {
    if (unit.kind === "removed") {
      const place = parseLinesKey(unit.anchor);
      if (place?.count === 0) marks.removedBefore.push(place.first);
    } else if (unit.kind === "added" || unit.kind === "changed") {
      const range = parseLinesKey(unit.key);
      if (range && range.count > 0)
        marks.lines.push({
          kind: unit.kind,
          first: range.first,
          last: range.first + range.count - 1,
        });
    }
  }
  return marks.lines.length + marks.removedBefore.length > 0 ? marks : null;
};

const HIGHLIGHT_PLUGINS = { markdown: lineMarksOf } satisfies {
  [Format in HighlightFormat]: HighlightPlugin<HighlightMarks[Format]>;
};

function hasPlugin(kind: string): kind is HighlightFormat {
  return Object.hasOwn(HIGHLIGHT_PLUGINS, kind);
}

/** The marks of one version, for the viewer of one format. */
export type LiveHighlight = {
  [Format in HighlightFormat]: {
    format: Format;
    /** The stored file of the version that the change list describes. */
    storedFileId: string;
    marks: HighlightMarks[Format];
  };
}[HighlightFormat];

/** The version that arrived live and its change row. */
export interface LiveChange {
  storedFileId: string;
  change: LibraryFileChangeView | null;
}

/**
 * The marks for a viewer of `format`, or null: no plug-in for the format, no
 * change row, a change of the whole file, or nothing that the keys place.
 */
export function highlightOf(
  format: FilePreviewFormat,
  live: LiveChange
): LiveHighlight | null {
  const { change, storedFileId } = live;
  // A whole-file change has the key `file`, which places no mark.
  if (!hasPlugin(format.kind) || !change) return null;
  const marks = HIGHLIGHT_PLUGINS[format.kind](change);
  return marks && { format: format.kind, storedFileId, marks };
}

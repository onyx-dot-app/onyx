import {
  highlightOf,
  lineMarksOf,
  MAX_MARKS,
  MAX_TEXT_LINES,
  parseLinesKey,
} from "@/lib/library/live/highlight";
import { feedEntry } from "@/lib/library/live/testUtils";
import {
  WHOLE_FILE_KEY,
  type LibraryFileChangeView,
  type UnitChange,
} from "@/lib/library/types";

function unit(overrides: Partial<UnitChange>): UnitChange {
  return {
    kind: "changed",
    key: "lines:1+1",
    anchor: null,
    label: null,
    before: "a",
    after: "b",
    ...overrides,
  };
}

function changeOf(
  changes: UnitChange[],
  overrides: Partial<LibraryFileChangeView> = {}
): LibraryFileChangeView {
  const base = feedEntry(4).change;
  if (!base) throw new Error("feedEntry has a change row");
  return { ...base, changes, changes_total: changes.length, ...overrides };
}

const MARKDOWN = { kind: "markdown" } as const;

describe("parseLinesKey", () => {
  it.each([
    ["lines:1+1", { first: 1, count: 1 }],
    ["lines:12+3", { first: 12, count: 3 }],
    ["lines:7+0", { first: 7, count: 0 }],
    [`lines:1+${MAX_TEXT_LINES}`, { first: 1, count: MAX_TEXT_LINES }],
    [`lines:${MAX_TEXT_LINES}+1`, { first: MAX_TEXT_LINES, count: 1 }],
    // The place after the last line of the largest text.
    [`lines:${MAX_TEXT_LINES + 1}+0`, { first: MAX_TEXT_LINES + 1, count: 0 }],
  ])("reads %s", (key, expected) => {
    expect(parseLinesKey(key)).toEqual(expected);
  });

  it.each([
    "lines:0+1",
    "lines:01+1",
    "lines:1+01",
    "lines:-1+1",
    "lines:1+-1",
    "lines:+1+1",
    "lines:1.5+1",
    "lines:1e3+1",
    "lines:1+1 ",
    " lines:1+1",
    "lines:1+1\n",
    "lines:1+1;lines:2+1",
    "lines:１+1",
    "Lines:1+1",
    "line:1+1",
    "lines:1",
    "lines:1+",
    "lines:+1",
    "file",
    "",
    "lines:999999+1",
    "lines:1+999999",
    `lines:${MAX_TEXT_LINES}+2`,
    `lines:${MAX_TEXT_LINES + 1}+1`,
    `lines:${MAX_TEXT_LINES + 2}+0`,
    "lines:1+1<img src=x onerror=alert(1)>",
    '"]<script>',
  ])("rejects %j", (key) => {
    expect(parseLinesKey(key)).toBeNull();
  });

  it("rejects a missing anchor", () => {
    expect(parseLinesKey(null)).toBeNull();
  });
});

describe("lineMarksOf", () => {
  it("gives the lines of added and changed units and the places of removed ones", () => {
    expect(
      lineMarksOf(
        changeOf([
          unit({ kind: "added", key: "lines:3+2" }),
          unit({ kind: "changed", key: "lines:9+1" }),
          unit({ kind: "removed", key: "lines:4+2", anchor: "lines:12+0" }),
        ])
      )
    ).toEqual({
      lines: [
        { kind: "added", first: 3, last: 4 },
        { kind: "changed", first: 9, last: 9 },
      ],
      removedBefore: [12],
    });
  });

  it("skips a unit whose key or anchor is not one", () => {
    expect(
      lineMarksOf(
        changeOf([
          unit({ key: "lines:3+0" }),
          unit({ key: "cell:B7" }),
          unit({ kind: "removed", key: "lines:4+1", anchor: null }),
          unit({ kind: "removed", key: "lines:4+1", anchor: "lines:4+1" }),
          unit({ kind: "unknown" as UnitChange["kind"], key: "lines:1+1" }),
          unit({ key: "lines:5+1" }),
        ])
      )
    ).toEqual({
      lines: [{ kind: "changed", first: 5, last: 5 }],
      removedBefore: [],
    });
  });

  it("reads at most MAX_MARKS units", () => {
    const many = Array.from({ length: MAX_MARKS + 50 }, (_, index) =>
      unit({ key: `lines:${index + 1}+1` })
    );
    expect(lineMarksOf(changeOf(many))?.lines).toHaveLength(MAX_MARKS);
  });

  it("gives nothing for a format with other keys", () => {
    expect(
      lineMarksOf(changeOf([unit({})], { format_name: "xlsx" }))
    ).toBeNull();
  });
});

describe("highlightOf", () => {
  const live = (change: LibraryFileChangeView | null) => ({
    storedFileId: "blob-4",
    change,
  });

  it("gives the Markdown marks of the stored file", () => {
    expect(highlightOf(MARKDOWN, live(changeOf([unit({})])))).toEqual({
      format: "markdown",
      storedFileId: "blob-4",
      marks: {
        lines: [{ kind: "changed", first: 1, last: 1 }],
        removedBefore: [],
      },
    });
  });

  it("gives nothing for a whole-file change", () => {
    const whole: UnitChange = unit({
      key: WHOLE_FILE_KEY,
      before: null,
      after: null,
    });
    expect(highlightOf(MARKDOWN, live(changeOf([whole])))).toBeNull();
  });

  it("gives nothing for an entry with no change row", () => {
    expect(highlightOf(MARKDOWN, live(null))).toBeNull();
  });

  it.each([
    { kind: "spreadsheet" },
    { kind: "office" },
    { kind: "code", language: "plaintext" },
    // An own property of every object is not a plug-in.
    { kind: "constructor" },
  ] as const)("gives nothing for the format $kind", (format) => {
    expect(
      highlightOf(
        format as Parameters<typeof highlightOf>[0],
        live(changeOf([unit({})]))
      )
    ).toBeNull();
  });

  it("gives nothing when no key places a mark", () => {
    expect(
      highlightOf(MARKDOWN, live(changeOf([unit({ key: "nope" })])))
    ).toBeNull();
  });
});

/**
 * @jest-environment jsdom
 */

import {
  breakListLine,
  decorateMarks,
  inlineMarks,
  listBreak,
  markName,
  toggleMark,
} from "@/lib/richInputMarks";

/** `text` as `[run, name]` pairs, one per run of equal marks. */
function runs(text: string): [string, string][] {
  const flags = inlineMarks(text);
  const out: [string, string][] = [];
  let start = 0;
  for (let k = 1; k <= text.length; k++) {
    if (k < text.length && flags[k] === flags[start]) continue;
    out.push([text.slice(start, k), markName(flags[start] ?? 0)]);
    start = k;
  }
  return out;
}

describe("inlineMarks", () => {
  it("styles the text between delimiters and keeps the delimiters", () => {
    expect(runs("a `code` b")).toEqual([
      ["a ", ""],
      ["`", "delimiter"],
      ["code", "code"],
      ["`", "delimiter"],
      [" b", ""],
    ]);
  });

  it.each([
    ["**b**", "bold"],
    ["*i*", "italic"],
    ["_i_", "italic"],
    ["__u__", "underline"],
    ["~~s~~", "strike"],
    ["***x***", "bold italic"],
  ])("reads %s as %s", (text, name) => {
    expect(runs(text).map(([, run]) => run)).toContain(name);
  });

  it.each([
    "snake_case_name",
    "** not bold **",
    "`unclosed",
    "~single~",
    "#no space",
    "####### seven",
  ])("leaves %s plain", (text) => {
    expect(runs(text)).toEqual([[text, ""]]);
  });

  it("does not read marks inside code", () => {
    expect(runs("`*a*`")).toEqual([
      ["`", "delimiter"],
      ["*a*", "code"],
      ["`", "delimiter"],
    ]);
  });

  it("nests an inner mark in an outer one", () => {
    expect(runs("*a **b** c*")).toContainEqual(["b", "bold italic"]);
  });

  it("marks a link label and dims its target", () => {
    expect(runs("[label](https://x.com/a_b)")).toEqual([
      ["[", "delimiter"],
      ["label", "link"],
      ["](https://x.com/a_b)", "delimiter"],
    ]);
  });

  it("marks a bare URL without its closing punctuation", () => {
    expect(runs("see https://y.com/p_q_r.")).toEqual([
      ["see ", ""],
      ["https://y.com/p_q_r", "link"],
      [".", ""],
    ]);
  });

  it.each(["1. one", "7. seven", "120. many", "- item", "  * nested", "+ x"])(
    "marks the list marker of %s",
    (text) => {
      expect(runs(text).map(([, name]) => name)).toContain("list");
    }
  );

  it("marks a heading by its level", () => {
    expect(runs("## Title")).toEqual([
      ["##", "delimiter h2"],
      [" Title", "h2"],
    ]);
  });

  it("reads the lines of a closed fence as code", () => {
    expect(runs("```ts\n*a*\n```")).toContainEqual(["*a*", "code"]);
    expect(runs("```ts\n*a*")).toContainEqual(["a", "italic"]);
  });

  it("does not let a mark cross a line", () => {
    expect(runs("*a\nb*")).toEqual([["*a\nb*", ""]]);
  });
});

describe("listBreak", () => {
  it("continues an ordered list from any number", () => {
    expect(listBreak("7. seven", 8)).toEqual({
      kind: "continue",
      marker: "8. ",
    });
  });

  it("keeps the bullet and the indent", () => {
    expect(listBreak("  - x", 5)).toEqual({
      kind: "continue",
      marker: "  - ",
    });
  });

  it("leaves the list from an empty item", () => {
    expect(listBreak("7. ", 3)).toEqual({ kind: "exit", length: 3 });
  });

  it("is a plain break outside a list or inside the marker", () => {
    expect(listBreak("plain", 2)).toBeNull();
    expect(listBreak("- x", 1)).toBeNull();
  });
});

function mount(html: string): HTMLDivElement {
  const el = document.createElement("div");
  el.contentEditable = "true";
  el.innerHTML = html;
  document.body.appendChild(el);
  return el;
}

function present<T>(value: T | null): T {
  if (value === null) throw new Error("missing node or selection");
  return value;
}

function select(node: Node | null, start: number, end = start): void {
  node = present(node);
  const range = document.createRange();
  range.setStart(node, start);
  range.setEnd(node, end);
  const selection = present(window.getSelection());
  selection.removeAllRanges();
  selection.addRange(range);
}

/** The number of characters before the caret. */
function caretOffset(el: HTMLElement): number {
  const caret = present(window.getSelection()).getRangeAt(0);
  const before = document.createRange();
  before.selectNodeContents(el);
  before.setEnd(caret.startContainer, caret.startOffset);
  return before.toString().length;
}

describe("decorateMarks", () => {
  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("wraps marks, keeps the text and keeps the caret offset", () => {
    const el = mount("a `code` b");
    select(el.firstChild, 8);
    decorateMarks(el);
    expect(el.innerHTML).toBe(
      'a <span data-md="delimiter">`</span><span data-md="code">code</span><span data-md="delimiter">`</span> b'
    );
    expect(el.textContent).toBe("a `code` b");
    expect(caretOffset(el)).toBe(8);
  });

  it("puts a character typed after the closing delimiter outside the mark", () => {
    const el = mount("`a`");
    decorateMarks(el);
    // A browser adds the character to the text node that holds the caret.
    present(present(el.lastChild).firstChild).textContent = "`x";
    select(present(el.lastChild).firstChild, 2);
    decorateMarks(el);
    expect(el.innerHTML).toBe(
      '<span data-md="delimiter">`</span><span data-md="code">a</span><span data-md="delimiter">`</span>x'
    );
    expect(caretOffset(el)).toBe(4);
  });

  it("removes a mark when its delimiter goes away", () => {
    const el = mount("**b**");
    decorateMarks(el);
    present(el.lastChild).remove();
    decorateMarks(el);
    expect(el.innerHTML).toBe("**b");
  });

  it("removes elements that a browser adds", () => {
    const el = mount('a<b>b</b><span style="font-weight: 600">c</span>');
    decorateMarks(el);
    expect(el.innerHTML).toBe("abc");
  });

  it("leaves a correct DOM alone", () => {
    const el = mount("**b** c");
    decorateMarks(el);
    const first = el.firstChild;
    decorateMarks(el);
    expect(el.firstChild).toBe(first);
  });

  it("styles text on both sides of a tile", () => {
    const el = mount('**a<span data-rich-tile="" data-text="/t"></span>b**');
    decorateMarks(el);
    expect(
      Array.from(el.querySelectorAll('[data-md="bold"]'), (n) => n.textContent)
    ).toEqual(["a", "b"]);
    expect(el.querySelector("[data-rich-tile]")?.parentElement).toBe(el);
  });
});

describe("toggleMark", () => {
  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("wraps the selection without its outer spaces", () => {
    const el = mount("a word b");
    select(el.firstChild, 1, 7);
    expect(toggleMark(el, "**")).toBe(true);
    expect(el.textContent).toBe("a **word** b");
    expect(present(window.getSelection()).toString()).toBe("word");
  });

  it("removes the pair around the selection", () => {
    const el = mount("a **word** b");
    select(el.firstChild, 4, 8);
    toggleMark(el, "**");
    expect(el.textContent).toBe("a word b");
  });

  it("does not take one `*` from a bold pair", () => {
    const el = mount("**word**");
    select(el.firstChild, 2, 6);
    toggleMark(el, "*");
    expect(el.textContent).toBe("***word***");
  });

  it("keeps a bold pair that the selection holds", () => {
    const el = mount("**word**");
    select(el.firstChild, 0, 8);
    toggleMark(el, "*");
    expect(el.textContent).toBe("***word***");
  });

  it("keeps the direction of a backward selection", () => {
    const el = mount("word");
    const text = present(el.firstChild);
    const selection = present(window.getSelection());
    selection.setBaseAndExtent(text, 4, text, 0);
    toggleMark(el, "**");
    expect(el.textContent).toBe("**word**");
    expect(selection.toString()).toBe("word");
    const range = selection.getRangeAt(0);
    expect(selection.focusNode).toBe(range.startContainer);
    expect(selection.focusOffset).toBe(range.startOffset);
  });

  it("inserts an empty pair around a caret", () => {
    const el = mount("ab");
    select(el.firstChild, 1);
    toggleMark(el, "__");
    expect(el.textContent).toBe("a____b");
    expect(caretOffset(el)).toBe(3);
  });
});

describe("breakListLine", () => {
  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("starts the next item of a list that does not start at 1", () => {
    const el = mount("7. seven");
    select(el.firstChild, 8);
    expect(breakListLine(el)).toBe(true);
    expect(el.textContent).toBe("7. seven\n8. ");
    expect(caretOffset(el)).toBe(12);
  });

  it("removes the marker of an empty item", () => {
    const el = mount("- a<br>- ");
    select(el.lastChild, 2);
    expect(breakListLine(el)).toBe(true);
    expect(el.innerHTML).toBe("- a<br><br>");
  });

  it("changes nothing on a list line inside a code fence", () => {
    const el = mount("```<br>- command<br>```");
    select(el.childNodes[2] ?? null, 9);
    expect(breakListLine(el)).toBe(false);
    expect(el.textContent).toBe("```- command```");
  });

  it("changes nothing on a plain line", () => {
    const el = mount("plain");
    select(el.firstChild, 5);
    expect(breakListLine(el)).toBe(false);
    expect(el.innerHTML).toBe("plain");
  });
});

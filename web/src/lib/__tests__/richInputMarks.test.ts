/**
 * @jest-environment jsdom
 */

import {
  breakListLine,
  decorateMarks,
  deleteTaskBoxAtCaret,
  indentListLine,
  inlineMarks,
  leaveTaskBoxes,
  linkTarget,
  listBreak,
  markRuns,
  readTaskBoxes,
  selectedTaskBoxes,
  toggleMark,
  toggleTaskBox,
} from "@/lib/richInputMarks";

/** `text` as `[run, name]` pairs, one per run of equal marks. */
function runs(text: string): [string, string][] {
  return markRuns(text, inlineMarks(text)).map((run) => [run.text, run.name]);
}

describe("inlineMarks", () => {
  it("styles the text between delimiters and keeps the delimiters", () => {
    expect(runs("a `code` b")).toEqual([
      ["a ", ""],
      ["`", "delimiter code code-start"],
      ["code", "code"],
      ["`", "delimiter code code-end"],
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
      ["`", "delimiter code code-start"],
      ["*a*", "code"],
      ["`", "delimiter code code-end"],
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
      ["## ", "delimiter h2"],
      ["Title", "h2"],
    ]);
  });

  it("reads the lines of a closed fence as code", () => {
    expect(runs("```ts\n*a*\n```")).toEqual([
      ["```ts", "delimiter code fence"],
      ["\n", ""],
      ["*a*", "code fence"],
      ["\n", ""],
      ["```", "delimiter code fence"],
    ]);
    expect(runs("```ts\n*a*")).toContainEqual(["a", "italic"]);
  });

  it("reads a quote, and the marks in it", () => {
    expect(runs("> a **b**")).toEqual([
      ["> ", "delimiter"],
      ["a ", "quote"],
      ["**", "delimiter"],
      ["b", "bold quote"],
      ["**", "delimiter"],
    ]);
    expect(runs("> > deep")).toEqual([
      ["> > ", "delimiter"],
      ["deep", "quote"],
    ]);
    expect(runs("a > b")).toEqual([["a > b", ""]]);
  });

  it("reads a list item or a heading in a quote", () => {
    expect(runs("> - item")).toContainEqual(["-", "list quote"]);
    expect(runs("> # Title")).toContainEqual(["Title", "h1 quote"]);
  });

  it("reads a task box after a list marker or at the start of a line", () => {
    expect(runs("- [ ] todo")).toContainEqual(["[ ]", "task"]);
    expect(runs("  1. [x] done")).toContainEqual(["[x]", "task done"]);
    expect(runs("[X] done")).toContainEqual(["[X]", "task done"]);
    expect(runs("see [x] here")).toEqual([["see [x] here", ""]]);
  });

  it("keeps a task box of a quoted line in the quote", () => {
    expect(runs("> - [x] done")).toContainEqual(["[x]", "task done quote"]);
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

  it("starts the next task as not done", () => {
    expect(listBreak("  3. [x] done", 13)).toEqual({
      kind: "continue",
      marker: "  4. [ ] ",
    });
    expect(listBreak("[x] done", 8)).toEqual({
      kind: "continue",
      marker: "[ ] ",
    });
    expect(listBreak("- [ ] ", 6)).toEqual({ kind: "exit", length: 6 });
    expect(listBreak("- [ ] a", 3)).toBeNull();
  });

  it("keeps the next item of a quoted list in the quote", () => {
    expect(listBreak("> - a", 5)).toEqual({
      kind: "continue",
      marker: "> - ",
    });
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
      'a <span data-md="delimiter code code-start">`</span><span data-md="code">code</span><span data-md="delimiter code code-end">`</span> b'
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
      '<span data-md="delimiter code code-start">`</span><span data-md="code">a</span><span data-md="delimiter code code-end">`</span>x'
    );
    expect(caretOffset(el)).toBe(4);
  });

  it("marks the placeholders that the check names, and warns on the rest", () => {
    const el = mount("Hi {{user.name}} and {{user.nmae}}, *{{x}}*");
    select(el.firstChild, 5);
    decorateMarks(el, (token) =>
      token === "{{user.name}}" ? "filled" : "unknown"
    );
    expect(el.innerHTML).toBe(
      'Hi <span data-md="placeholder edge open">{{</span><span data-md="placeholder">user.name</span><span data-md="placeholder edge close">}}</span> and <span data-md="placeholder unknown edge open">{{</span><span data-md="placeholder unknown">user.nmae</span><span data-md="placeholder unknown edge close">}}</span>, <span data-md="delimiter">*</span><span data-md="italic placeholder unknown edge open">{{</span><span data-md="italic placeholder unknown">x</span><span data-md="italic placeholder unknown edge close">}}</span><span data-md="delimiter">*</span>'
    );
    expect(caretOffset(el)).toBe(5);
  });

  it("marks a placeholder with no value for the caller as empty", () => {
    const el = mount("{{user.city}}");
    decorateMarks(el, () => "empty");
    expect(el.innerHTML).toBe(
      '<span data-md="placeholder empty edge open">{{</span><span data-md="placeholder empty">user.city</span><span data-md="placeholder empty edge close">}}</span>'
    );
  });

  it("marks a placeholder in a link destination", () => {
    const el = mount("[Me](https://x.io/{{user.email}})");
    decorateMarks(el, () => "filled");
    expect(
      Array.from(el.querySelectorAll('[data-md~="placeholder"]'), (mark) =>
        mark.getAttribute("data-md")
      )
    ).toEqual([
      "delimiter placeholder edge open",
      "delimiter placeholder",
      "delimiter placeholder edge close",
    ]);
  });

  it("marks a placeholder whose name sits on its own line", () => {
    const el = mount("{{\nuser.name\n}}");
    decorateMarks(el, () => "filled");
    expect(el.querySelectorAll('[data-md~="placeholder"]').length).toBe(3);
  });

  it("keeps two placeholders side by side apart", () => {
    const el = mount("{{a}}{{b}}");
    decorateMarks(el, () => "filled");
    expect(
      Array.from(el.querySelectorAll("[data-md]"), (mark) => mark.textContent)
    ).toEqual(["{{", "a", "}}", "{{", "b", "}}"]);
  });

  it("leaves `{{name}}` as plain text without a check", () => {
    const el = mount("Hi {{user.name}}");
    decorateMarks(el);
    expect(el.innerHTML).toBe("Hi {{user.name}}");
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

  it("inserts the pair in the block element that holds the caret", () => {
    const el = mount("<div>a</div><div>b</div>");
    select(el.children[1]?.firstChild ?? null, 0);
    toggleMark(el, "**");
    expect(el.children[0]?.textContent).toBe("a");
    expect(el.children[1]?.textContent).toBe("****b");
    select(el.children[0]?.firstChild ?? null, 1);
    toggleMark(el, "**");
    expect(el.children[0]?.textContent).toBe("a****");
    expect(el.children[1]?.textContent).toBe("****b");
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

  it("continues the item of a caret at the end of a block element", () => {
    const el = mount("<div>- a</div><div>- b</div>");
    select(el.children[0]?.firstChild ?? null, 3);
    expect(breakListLine(el)).toBe(true);
    expect(el.children[0]?.textContent).toBe("- a\n- ");
    expect(el.children[1]?.textContent).toBe("- b");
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

  it("moves an empty nested item one level out", () => {
    const el = mount("- a\n  - b\n  - ");
    select(el.firstChild, 14);
    expect(breakListLine(el)).toBe(true);
    expect(el.textContent).toBe("- a\n  - b\n- ");
    expect(caretOffset(el)).toBe(12);
  });
});

describe("indentListLine", () => {
  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("moves an item below the item before it", () => {
    const el = mount("- a\n- b");
    select(el.firstChild, 7);
    expect(indentListLine(el, false)).toBe("moved");
    expect(el.textContent).toBe("- a\n  - b");
    expect(caretOffset(el)).toBe(9);
  });

  it("numbers an ordered item for its new level", () => {
    const el = mount("1. a\n   1. b\n2. c");
    select(el.firstChild, 17);
    expect(indentListLine(el, false)).toBe("moved");
    expect(el.textContent).toBe("1. a\n   1. b\n   2. c");
    expect(indentListLine(el, true)).toBe("moved");
    expect(el.textContent).toBe("1. a\n   1. b\n2. c");
  });

  it("keeps an item that has no such level", () => {
    const el = mount("- a\n- b");
    select(el.firstChild, 3);
    expect(indentListLine(el, false)).toBe("kept");
    expect(indentListLine(el, true)).toBe("kept");
    expect(el.textContent).toBe("- a\n- b");
  });

  it("moves an item of a quoted list after the quote marks", () => {
    const el = mount("> - a\n> - b");
    select(el.firstChild, 11);
    expect(indentListLine(el, false)).toBe("moved");
    expect(el.textContent).toBe("> - a\n>   - b");
  });

  it("moves an item that starts a block element in its own block", () => {
    const el = mount("<div>- a</div><div>- b</div>");
    select(el.children[1]?.firstChild ?? null, 3);
    expect(indentListLine(el, false)).toBe("moved");
    expect(el.children[0]?.textContent).toBe("- a");
    expect(el.children[1]?.textContent).toBe("  - b");
  });

  it("reads a caret at the end of a block element as in that block", () => {
    const el = mount("<div>- a</div><div>- b</div>");
    select(el.children[0]?.firstChild ?? null, 3);
    expect(indentListLine(el, false)).toBe("kept");
    expect(el.children[1]?.textContent).toBe("- b");
    select(el.children[1]?.firstChild ?? null, 0);
    expect(indentListLine(el, false)).toBe("moved");
    expect(el.children[0]?.textContent).toBe("- a");
    expect(el.children[1]?.textContent).toBe("  - b");
  });

  it("is null outside a list item", () => {
    const el = mount("plain");
    select(el.firstChild, 5);
    expect(indentListLine(el, false)).toBeNull();
  });
});

describe("task boxes", () => {
  it("lists the boxes of the input with their states and texts", () => {
    const el = mount("- [ ] a\n- [x] b c");
    decorateMarks(el);
    expect(
      readTaskBoxes(el, el).map(({ done, label }) => [done, label])
    ).toEqual([
      [false, "a"],
      [true, "b c"],
    ]);
  });

  it("checks and clears a box, and the marks follow", () => {
    const el = mount("- [ ] a");
    decorateMarks(el);
    toggleTaskBox(present(readTaskBoxes(el, el)[0]?.element ?? null));
    decorateMarks(el);
    expect(el.textContent).toBe("- [x] a");
    expect(readTaskBoxes(el, el).map((box) => box.done)).toEqual([true]);
    toggleTaskBox(present(readTaskBoxes(el, el)[0]?.element ?? null));
    expect(el.textContent).toBe("- [ ] a");
  });

  it("moves the caret over a box and its space as one unit", () => {
    const el = mount("- [ ] a");
    decorateMarks(el);
    const box = present(el.querySelector('[data-md~="task"]')).firstChild;
    // From the text, one step to the left goes to the start of the box.
    select(box, 2);
    expect(leaveTaskBoxes(el, 6)).toBe(2);
    // From the start of the box, one step to the right goes after its space.
    select(box, 1);
    expect(leaveTaskBoxes(el, 2)).toBe(6);
    // A caret at an edge of the box stays.
    expect(leaveTaskBoxes(el, 6)).toBe(6);
  });

  it("extends a selection over the whole box", () => {
    const el = mount("- [ ] a");
    decorateMarks(el);
    const box = present(el.querySelector('[data-md~="task"]')).firstChild;
    present(window.getSelection()).setBaseAndExtent(
      present(el.firstChild),
      0,
      present(box),
      1
    );
    expect(leaveTaskBoxes(el, 2)).toBe(6);
    expect(present(window.getSelection()).toString()).toBe("- [ ] ");
    expect(selectedTaskBoxes(el).size).toBe(1);
  });

  it("deletes a box and its space as one unit", () => {
    const el = mount("- [ ] a");
    decorateMarks(el);
    select(el.lastChild, 1);
    expect(deleteTaskBoxAtCaret(el, true)).toBe(false);
    expect(deleteTaskBoxAtCaret(el, false)).toBe(true);
    expect(el.textContent).toBe("- a");
    expect(el.querySelector('[data-md~="task"]')).toBeNull();
  });

  it("ends the text of a box at a line break element and at a block element", () => {
    const el = mount("- [ ] a<br>- [x] b");
    decorateMarks(el);
    expect(readTaskBoxes(el, el).map(({ label }) => label)).toEqual(["a", "b"]);
    const blocks = mount("<div>- [ ] one two</div><div>- [x] three</div>");
    decorateMarks(blocks);
    expect(readTaskBoxes(blocks, blocks).map(({ label }) => label)).toEqual([
      "one two",
      "three",
    ]);
  });

  it("keeps the text of a tile in the text of a box", () => {
    const el = mount(
      '- [ ] run <span data-rich-tile contenteditable="false">/review</span> now<br>- [ ] next'
    );
    decorateMarks(el);
    expect(readTaskBoxes(el, el).map(({ label }) => label)).toEqual([
      "run /review now",
      "next",
    ]);
  });

  it("deletes a box at the start of a block element only for a caret in that block", () => {
    const el = mount("<div>hello</div><div>[ ] task</div>");
    decorateMarks(el);
    select(el.children[0]?.firstChild ?? null, 5);
    expect(deleteTaskBoxAtCaret(el, true)).toBe(false);
    expect(el.children[1]?.textContent).toBe("[ ] task");
    select(el.children[1] ?? null, 0);
    expect(deleteTaskBoxAtCaret(el, true)).toBe(true);
    expect(el.children[0]?.textContent).toBe("hello");
    expect(el.children[1]?.textContent).toBe("task");
  });

  it("deletes a box of a block element that comes after an empty block element", () => {
    const el = mount("<div>a</div><div></div><div>[ ] task</div>");
    decorateMarks(el);
    select(el.children[0]?.firstChild ?? null, 1);
    expect(deleteTaskBoxAtCaret(el, true)).toBe(false);
    select(el.children[1] ?? null, 0);
    expect(deleteTaskBoxAtCaret(el, true)).toBe(false);
    select(el.children[2] ?? null, 0);
    expect(deleteTaskBoxAtCaret(el, true)).toBe(true);
    // The empty block stays, and the caret stays in the block of the box.
    expect(Array.from(el.children, (child) => child.textContent)).toEqual([
      "a",
      "",
      "task",
    ]);
    const caret = present(window.getSelection()).getRangeAt(0);
    expect(el.children[2]?.contains(caret.startContainer)).toBe(true);
  });

  it("deletes a box at the end of a block element only for a caret in that block", () => {
    const el = mount("<div>[ ] </div><div>b</div>");
    decorateMarks(el);
    select(el.children[1]?.firstChild ?? null, 0);
    expect(deleteTaskBoxAtCaret(el, false)).toBe(false);
    expect(el.children[0]?.textContent).toBe("[ ] ");
  });

  it("does not delete where the caret is not at a box", () => {
    const el = mount("- [ ] a");
    decorateMarks(el);
    select(el.lastChild, 2);
    expect(deleteTaskBoxAtCaret(el, false)).toBe(false);
    expect(el.textContent).toBe("- [ ] a");
  });
});

describe("linkTarget", () => {
  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("gives the target of a label and of a bare URL", () => {
    const el = mount("[docs](https://a.com) and https://b.com");
    decorateMarks(el);
    const [label, bare] = el.querySelectorAll('[data-md~="link"]');
    expect(linkTarget(el, label?.firstChild ?? null)).toBe("https://a.com");
    expect(linkTarget(el, bare ?? null)).toBe("https://b.com");
  });

  it("reads a bare URL that is in more than one span", () => {
    const el = mount(
      '<span data-md="link">https://exam</span><span data-md="link">ple.com</span>'
    );
    const [first, second] = el.querySelectorAll('[data-md~="link"]');
    expect(linkTarget(el, first ?? null)).toBe("https://example.com");
    expect(linkTarget(el, second ?? null)).toBe("https://example.com");
  });

  it("ends a bare URL at a block element", () => {
    const el = mount(
      "<div>https://one.example</div><div>https://two.example</div>"
    );
    decorateMarks(el);
    const [first, second] = el.querySelectorAll('[data-md~="link"]');
    expect(linkTarget(el, first ?? null)).toBe("https://one.example");
    expect(linkTarget(el, second ?? null)).toBe("https://two.example");
  });

  it("is null for text that is not a link, or a target that is not http(s)", () => {
    const el = mount("plain [x](javascript:alert)");
    decorateMarks(el);
    expect(linkTarget(el, el.firstChild)).toBeNull();
    expect(linkTarget(el, el.querySelector('[data-md~="link"]'))).toBeNull();
  });
});

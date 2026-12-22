import { render } from "@tests/setup/test-utils";
import { AnswerMarkdown } from "@/lib/answerText/components";
import {
  scrollRangeIntoView,
  collectChatFindRanges,
  revealFoldedMatch,
} from "@/lib/chatFind/highlights";
import { answerFindSegments, findOccurrences } from "@/lib/chatFind/match";

const CALLOUT_AND_DETAILS =
  "> [!NOTE]\n> Mind the note.\n\n<details><summary>More note</summary>\n\nHidden note text.\n\n</details>";
const HTML_AND_FOOTNOTE =
  "A <b>note</b> here[^1].\n\n<div>note block</div>\n\n[^1]: The footnote note.";

function renderAnswer(content: string): HTMLElement {
  const { container } = render(
    <div data-chat-find-text="answer:2">
      <AnswerMarkdown content={content} />
    </div>
  );
  return container;
}

test.each([
  [CALLOUT_AND_DETAILS, 3],
  [HTML_AND_FOOTNOTE, 2],
])(
  "the rendered answer and its searched text hold the same matches",
  (content, expected) => {
    const root = renderAnswer(content);
    const ranges = collectChatFindRanges(root, "note").get("answer:2") ?? [];
    const counted = answerFindSegments(content).reduce(
      (count, segment) => count + findOccurrences(segment, "note").length,
      0
    );
    expect(counted).toBe(expected);
    expect(ranges).toHaveLength(expected);
  }
);

test("a match in a closed details opens it; one in its summary does not", () => {
  const root = renderAnswer(CALLOUT_AND_DETAILS);
  const details = root.querySelector("details");
  const [, inSummary, inBody] =
    collectChatFindRanges(root, "note").get("answer:2") ?? [];
  if (!details || !inSummary || !inBody) throw new Error("missing matches");

  revealFoldedMatch(inSummary, root);
  expect(details.open).toBe(false);
  revealFoldedMatch(inBody, root);
  expect(details.open).toBe(true);
});

test("a match after a CRLF covers the matched text in the node", () => {
  const root = document.createElement("div");
  const scope = document.createElement("p");
  scope.setAttribute("data-chat-find-text", "row-1");
  scope.textContent = "a\r\nfoo";
  root.append(scope);

  const ranges = collectChatFindRanges(root, "foo").get("row-1") ?? [];
  expect(ranges.map((range) => range.toString())).toEqual(["foo"]);
});

test("a match never spans an inline image", () => {
  const content = "foo![alt](https://example.com/a.png)bar\n\nfoobar";
  const root = renderAnswer(content);
  const ranges = collectChatFindRanges(root, "foobar").get("answer:2") ?? [];
  const counted = answerFindSegments(content).reduce(
    (count, segment) => count + findOccurrences(segment, "foobar").length,
    0
  );
  expect(counted).toBe(1);
  expect(ranges).toHaveLength(1);
  const [range] = ranges;
  const paragraphs = root.querySelectorAll("p");
  expect(paragraphs).toHaveLength(2);
  expect(paragraphs[1]?.contains(range?.startContainer ?? null)).toBe(true);
});

test("find splits plain fenced code at source newlines and joins highlighted tokens on the same line", () => {
  const { container } = render(
    <div data-chat-find-text="user:1">
      <pre>
        <code>
          {"before\r\nplain\n"}
          <span>high</span>
          <span>light</span>
        </code>
      </pre>
    </div>
  );
  const matches = (query: string) =>
    collectChatFindRanges(container, query)
      .get("user:1")
      ?.map((range) => range.toString());
  expect(matches("before plain")).toEqual([]);
  expect(matches("plain high")).toEqual([]);
  expect(matches("highlight")).toEqual(["highlight"]);
  expect(matches("plain")).toEqual(["plain"]);
});

test("find skips the fold row of long code", () => {
  const code = Array.from({ length: 60 }, (_, line) => `line ${line}`).join(
    "\n"
  );
  const root = renderAnswer("```text\n" + code + "\n```");
  expect(root).toHaveTextContent("Show all");
  expect(collectChatFindRanges(root, "show all").get("answer:2") ?? []).toEqual(
    []
  );
});

test("a match below a table's own scroll view scrolls the table to it", () => {
  const rect = (top: number, bottom: number) =>
    ({
      top,
      bottom,
      left: 0,
      right: 100,
      width: 100,
      height: bottom - top,
    }) as DOMRect;
  const container = document.createElement("div");
  const table = document.createElement("div");
  const cell = document.createElement("p");
  cell.textContent = "match";
  table.append(cell);
  container.append(table);
  document.body.append(container);
  Object.defineProperty(table, "scrollHeight", { value: 900 });
  Object.defineProperty(table, "clientHeight", { value: 384 });
  table.getBoundingClientRect = () => rect(100, 484);
  container.getBoundingClientRect = () => rect(0, 2000);
  const range = document.createRange();
  range.selectNodeContents(cell);
  range.getBoundingClientRect = () => rect(700, 720);

  scrollRangeIntoView(container, range, () => {});

  expect(table.scrollTop).toBe(720 - 484 + 16);
  container.remove();
});

test("a match in a table's pinned header row does not scroll the table", () => {
  const rect = (top: number, bottom: number) =>
    ({
      top,
      bottom,
      left: 0,
      right: 100,
      width: 100,
      height: bottom - top,
    }) as DOMRect;
  const container = document.createElement("div");
  const scroller = document.createElement("div");
  scroller.innerHTML = "<table><thead><tr><th>match</th></tr></thead></table>";
  container.append(scroller);
  document.body.append(container);
  Object.defineProperty(scroller, "scrollHeight", { value: 900 });
  Object.defineProperty(scroller, "clientHeight", { value: 384 });
  scroller.scrollTop = 200;
  scroller.getBoundingClientRect = () => rect(100, 484);
  scroller.querySelector("thead")!.getBoundingClientRect = () => rect(100, 136);
  container.getBoundingClientRect = () => rect(0, 2000);
  const range = document.createRange();
  range.selectNodeContents(scroller.querySelector("th")!);
  range.getBoundingClientRect = () => rect(108, 128);

  scrollRangeIntoView(container, range, () => {});

  expect(scroller.scrollTop).toBe(200);
  container.remove();
});

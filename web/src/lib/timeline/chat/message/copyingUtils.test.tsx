import { answerToClipboard } from "./copyingUtils";

test("rich answer copy keeps source links, code indentation, tables, images, emphasis and math", () => {
  const markdown = [
    "# Heading",
    "*emphasis* and `inline` [[1]](https://placeholder.invalid)",
    "![Chart](https://example.com/chart.png)",
    "```js\nif (ready) {\n  run();\n}\n```",
    "| Name |\n| --- |\n| Onyx |",
    "$$x^2$$",
    "> [!WARNING]\n> Read first.",
    "[unsafe](javascript:alert(1))",
  ].join("\n\n");
  const { html } = answerToClipboard([markdown], () => ({
    text: "Design notes",
    href: "https://example.com/source",
  }));
  const body = new DOMParser().parseFromString(html, "text/html").body;
  expect(body.querySelector("pre > code")?.textContent).toBe(
    "if (ready) {\n  run();\n}\n"
  );
  expect(body.querySelectorAll("table")).toHaveLength(1);
  expect(body.querySelector("table td")?.textContent).toBe("Onyx");
  expect(
    body.querySelector("a[href='https://example.com/source']")?.textContent
  ).toBe("Design notes");
  expect(body.querySelector("img")?.alt).toBe("Chart");
  expect(body.querySelector("em")?.textContent).toBe("emphasis");
  expect(body.querySelector("blockquote strong")?.textContent).toBe("WARNING");
  expect(body.querySelector("math annotation")?.textContent).toBe("x^2");
  expect(body.querySelector("button, a[href^='javascript:']")).toBeNull();
});

test("plain answer copy converts a Markdown table and preserves identical lines in fenced and indented code", () => {
  const table = "| left | right |\n| --- | --- |\n| **a** | b\\|c |";
  const code = [
    "```text",
    table,
    "```",
    "",
    "    | left | right |",
    "",
    "~~~",
    table,
    "~~~",
  ].join("\n");
  const markdown = [code, table, "A paragraph.", "| plain prose |"].join(
    "\n\n"
  );
  expect(answerToClipboard([markdown], () => null).text).toBe(
    [code, "left\tright\n**a**\tb|c", "A paragraph.", "| plain prose |"].join(
      "\n\n"
    )
  );
});

test.each(["\n", "\r\n", "\r"])(
  "table copy preserves %j line endings",
  (eol) => {
    const markdown = [
      "| H |",
      "| --- |",
      "| V |",
      "",
      "Keep this paragraph.",
    ].join(eol);
    expect(answerToClipboard([markdown], () => null).text).toBe(
      ["H", "V", "", "Keep this paragraph."].join(eol)
    );
  }
);

test("a header-only table keeps its final newline when present", () => {
  for (const ending of ["", "\r\n"]) {
    expect(
      answerToClipboard(["| H |\r| --- |" + ending], () => null).text
    ).toBe("H" + ending);
  }
});

test("rich copy matches displayed chat images and link destinations", () => {
  const markdown =
    "[chart.png](/api/chat/file/x) [data.csv](/api/chat/file/y) [email](user@example.com) [site](example.com) [unsafe](javascript:alert(1))";
  const { html } = answerToClipboard([markdown], () => null);
  const body = new DOMParser().parseFromString(html, "text/html").body;
  expect(body.querySelector("img")?.getAttribute("src")).toBe(
    "/api/chat/file/x"
  );
  expect(body.querySelector("img")?.alt).toBe("chart.png");
  expect(
    Array.from(body.querySelectorAll("a[href]"), (link) =>
      link.getAttribute("href")
    )
  ).toEqual([
    "/api/chat/file/y",
    "mailto:user@example.com",
    "https://example.com",
  ]);
});

test("footnotes point to protected, distinct targets across answer blocks", () => {
  const { html } = answerToClipboard(
    ["One[^1].\n\n[^1]: First", "Two[^1].\n\n[^1]: Second"],
    () => null
  );
  const body = new DOMParser().parseFromString(html, "text/html").body;
  const ids = Array.from(body.querySelectorAll("[id]"), (node) => node.id);
  expect(new Set(ids).size).toBe(ids.length);
  expect(ids.every((id) => id.startsWith("user-content-"))).toBe(true);
  for (const link of body.querySelectorAll("a[href^='#']")) {
    expect(ids).toContain(link.getAttribute("href")?.slice(1));
  }
  for (const node of body.querySelectorAll("[aria-describedby]")) {
    expect(ids).toContain(node.getAttribute("aria-describedby"));
  }
});

test("answer copy keeps a mermaid diagram's source as a code block", () => {
  const source = "graph TD\n  A --> B";
  const { text, html } = answerToClipboard(
    ["```mermaid\n" + source + "\n```"],
    () => null
  );

  expect(text).toBe("```mermaid\n" + source + "\n```");
  const body = new DOMParser().parseFromString(html, "text/html").body;
  expect(body.querySelector("pre > code")?.textContent).toBe(source + "\n");
  expect(body.querySelector("svg")).toBeNull();
});

test("a block with its own resolver links its citations to its own sources", () => {
  const block = "See [[1]](https://placeholder.invalid).";
  const { html } = answerToClipboard(
    [block, block],
    () => ({ text: "Turn source", href: "https://example.com/turn" }),
    [
      undefined,
      () => ({ text: "Agent source", href: "https://example.com/agent" }),
    ]
  );
  const body = new DOMParser().parseFromString(html, "text/html").body;
  expect(
    Array.from(body.querySelectorAll("a"), (link) => link.getAttribute("href"))
  ).toEqual(["https://example.com/turn", "https://example.com/agent"]);
});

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

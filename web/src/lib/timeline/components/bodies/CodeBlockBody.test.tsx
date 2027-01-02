import {
  act,
  render,
  screen,
  waitFor,
  waitForHighlightedCode,
} from "@tests/setup/test-utils";
import userEvent from "@testing-library/user-event";
import { CHAT_FIND_UNFOLD_EVENT } from "@/lib/chatFind/highlights";
import { MAX_HIGHLIGHTED_CHARACTERS } from "@/lib/codeHighlight/hooks";
import { CodeBlockBody } from "@/lib/timeline/components/bodies/CodeBlockBody";
import { RunStepOpenContext } from "@/lib/timeline/components/RunStep";

const LONG_LINE = `curl -X POST https://api.example.com/v1/chat -d '${"x".repeat(200)}'`;

function lines(container: HTMLElement): Element | null {
  return container.querySelector(".answer-code-source");
}

function shikiTokens(container: HTMLElement): Element[] {
  return Array.from(
    container.querySelectorAll(
      '.answer-code-source code > span span[style*="--shiki"]'
    )
  );
}

test("a tagged block wraps long lines until the user turns wrapping off", async () => {
  const { container } = render(
    <CodeBlockBody code={LONG_LINE} language="bash" />
  );
  expect(lines(container)).not.toHaveAttribute("data-nowrap");

  await userEvent.click(screen.getByRole("button", { name: "Unwrap" }));
  expect(lines(container)).toHaveAttribute("data-nowrap");

  await userEvent.click(screen.getByRole("button", { name: "Wrap" }));
  expect(lines(container)).not.toHaveAttribute("data-nowrap");
});

test("a block shows plain text first, then Shiki tokens", async () => {
  const { container } = render(
    <CodeBlockBody code={"const answer = 42;"} language="ts" />
  );
  expect(shikiTokens(container)).toHaveLength(0);
  expect(container).toHaveTextContent("const answer = 42;");

  await waitFor(() => expect(shikiTokens(container).length).toBeGreaterThan(0));
  expect(container).toHaveTextContent("const answer = 42;");
});

test("a streaming block keeps its growing last line plain", async () => {
  const { container } = render(
    <CodeBlockBody
      code={"/* a comment\nthat ends */\nconst x"}
      language="ts"
      streaming
    />
  );

  await waitFor(() => expect(shikiTokens(container).length).toBeGreaterThan(0));
  const codeLines = container.querySelectorAll(
    ".answer-code-source code > span"
  );
  expect(codeLines[1]?.querySelector("span[style]")).not.toBeNull();
  expect(codeLines).toHaveLength(2);
  expect(container.querySelector("pre code")?.lastChild?.textContent).toBe(
    "const x"
  );
});

test("each line with a line after it is a block, and the text stays the same", async () => {
  const code = "const a = 1;\n\n/* a comment\nthat ends */\nconst x";
  const { container, rerender } = render(
    <CodeBlockBody code={code} language="ts" streaming />
  );
  const source = () => container.querySelector(".answer-code-source code");
  const displays = () =>
    Array.from(source()?.children ?? [], (line) =>
      line.classList.contains("block")
    );
  await waitFor(() => expect(displays()).toEqual([true, true, true, true]));
  expect(source()?.textContent).toBe(code);

  const firstToken = source()?.firstChild?.firstChild;
  rerender(<CodeBlockBody code={code} language="ts" />);
  await waitFor(() =>
    expect(displays()).toEqual([true, true, true, true, false])
  );
  expect(source()?.textContent).toBe(code);
  // The nodes stay, so a selection in them stays.
  expect(source()?.firstChild?.firstChild).toBe(firstToken);
});

test("code that grows while streaming ends highlighted like finished code", async () => {
  const steps = [
    "/* a comment",
    "/* a comment\nthat spans",
    "/* a comment\nthat spans\nlines */\nconst s = `a",
    "/* a comment\nthat spans\nlines */\nconst s = `a\nb`;\nconst n = 1;",
  ];
  const finalCode = steps[steps.length - 1] ?? "";
  const linesHtml = (container: HTMLElement) =>
    Array.from(
      container.querySelectorAll(".answer-code-source code > span")
    ).map((line) => line.innerHTML);

  const streamed = render(<CodeBlockBody code="" language="ts" streaming />);
  for (const step of steps) {
    streamed.rerender(<CodeBlockBody code={step} language="ts" streaming />);
    if (step.includes("\n")) {
      await waitFor(() =>
        expect(shikiTokens(streamed.container).length).toBeGreaterThan(0)
      );
    }
  }
  streamed.rerender(<CodeBlockBody code={finalCode} language="ts" />);
  await waitFor(() =>
    expect(
      Array.from(
        streamed.container.querySelectorAll(".answer-code-source code > span")
      )
        .at(-1)
        ?.querySelector("span[style]")
    ).not.toBeNull()
  );

  const finished = render(<CodeBlockBody code={finalCode} language="ts" />);
  await waitFor(() =>
    expect(linesHtml(finished.container)).toEqual(linesHtml(streamed.container))
  );
  expect(linesHtml(finished.container)).toHaveLength(6);
});

test("the header shows the file name in place of the language", async () => {
  render(<CodeBlockBody code="x" language="ts" fileName="src/a.ts" />);
  expect(screen.getByText("src/a.ts")).toBeInTheDocument();
  expect(screen.queryByText("ts")).toBeNull();
  await waitForHighlightedCode("ts");
});

test("an untagged block gets a header with copy and wrap controls", () => {
  const { container } = render(<CodeBlockBody code="plain words" />);
  const header = container.querySelector(".opal-code-panel-header");
  expect(header).toHaveTextContent("text");
  expect(header?.querySelectorAll("button")).toHaveLength(2);
  expect(screen.getByRole("button", { name: "Unwrap" })).toBeInTheDocument();
});

test.each([
  ["dos", "echo off"],
  ["gitignore", "# build output"],
  ["tsx", "const a = <div />;"],
])("a %s block gets Shiki tokens", async (language, code) => {
  const { container } = render(
    <CodeBlockBody code={code} language={language} />
  );
  await waitFor(() => expect(shikiTokens(container).length).toBeGreaterThan(0));
});

test.each([false, true])(
  "code above the highlight cap stays plain (streaming=%s)",
  async (streaming) => {
    // Highlight a small block first, so the grammar is loaded and cached.
    const small = render(<CodeBlockBody code="const a = 1;" language="ts" />);
    await waitFor(() =>
      expect(shikiTokens(small.container).length).toBeGreaterThan(0)
    );

    const code = `const a = 1;\n${"// filler\n".repeat(MAX_HIGHLIGHTED_CHARACTERS / 9)}`;
    expect(code.length).toBeGreaterThan(MAX_HIGHLIGHTED_CHARACTERS);
    const { container } = render(
      <CodeBlockBody code={code} language="ts" streaming={streaming} />
    );
    // Only finished code folds.
    if (!streaming) {
      await userEvent.click(screen.getByRole("button", { name: "Show all" }));
    }
    await act(async () => {});
    expect(shikiTokens(container)).toHaveLength(0);
  }
);

test("long finished code shows its first lines until Show all", async () => {
  const code = Array.from({ length: 30 }, (_, i) => `line ${i + 1}`).join("\n");
  const { container } = render(<CodeBlockBody code={code} />);
  expect(lines(container)).toHaveTextContent("line 16");
  expect(lines(container)).not.toHaveTextContent("line 17");
  expect(screen.getByRole("button", { name: "Show all" })).toBeVisible();

  await userEvent.click(screen.getByRole("button", { name: "Show all" }));
  expect(container).toHaveTextContent("line 30");
  expect(screen.queryByRole("button", { name: "Show all" })).toBeNull();

  await userEvent.click(screen.getByRole("button", { name: "Show less" }));
  expect(lines(container)).not.toHaveTextContent("line 17");
  expect(screen.getByRole("button", { name: "Show all" })).toBeVisible();
});

test("find in chat opens folded code at a match below the fold", () => {
  const code = Array.from({ length: 30 }, (_, i) => `line ${i + 1}`).join("\n");
  const { container } = render(<CodeBlockBody code={code} />);
  const folded = container.querySelector('[data-chat-find-fold="closed"]');
  expect(folded).toHaveTextContent("line 17");
  expect(folded).toHaveTextContent("line 30");

  act(() => {
    folded?.dispatchEvent(new Event(CHAT_FIND_UNFOLD_EVENT));
  });
  expect(lines(container)).toHaveTextContent("line 30");
  expect(screen.queryByRole("button", { name: "Show all" })).toBeNull();
});

test("streaming code never folds", () => {
  const code = Array.from({ length: 30 }, (_, i) => `line ${i + 1}`).join("\n");
  render(<CodeBlockBody code={code} streaming />);
  expect(screen.queryByRole("button", { name: "Show all" })).toBeNull();
});

test("answer code uses the main UI mono size; code in a run step stays small", async () => {
  const answer = render(<CodeBlockBody code="x = 1" language="py" />);
  await waitFor(() =>
    expect(shikiTokens(answer.container).length).toBeGreaterThan(0)
  );
  expect(answer.container.querySelector(".opal-code-panel")).toHaveAttribute(
    "data-code-font",
    "main-ui-mono"
  );
  answer.unmount();

  const nested = render(
    <RunStepOpenContext.Provider
      value={{ openIds: new Set(), setOpen: () => {} }}
    >
      <CodeBlockBody code="x = 1" language="py" />
    </RunStepOpenContext.Provider>
  );
  await waitFor(() =>
    expect(shikiTokens(nested.container).length).toBeGreaterThan(0)
  );
  expect(nested.container.querySelector(".opal-code-panel")).toHaveAttribute(
    "data-code-font",
    "secondary-mono"
  );
});

test("in a run step, a block with controls keeps the title row that holds them", () => {
  render(
    <RunStepOpenContext.Provider
      value={{ openIds: new Set(), setOpen: () => {} }}
    >
      <CodeBlockBody
        code="graph TD; A-->B"
        language="mermaid"
        controls={<button type="button">Show source</button>}
        view={<svg />}
      />
    </RunStepOpenContext.Provider>
  );
  expect(screen.getByRole("button", { name: "Show source" })).toBeVisible();
});

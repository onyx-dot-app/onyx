import {
  render,
  screen,
  waitFor,
  waitForHighlightedCode,
} from "@tests/setup/test-utils";
import "@testing-library/jest-dom";
import MinimalMarkdown from "./MinimalMarkdown";

describe("MinimalMarkdown", () => {
  describe("Link handling", () => {
    test("converts bare email markdown links to mailto links", () => {
      render(
        <MinimalMarkdown content="[support@anthropic.com](support@anthropic.com)" />
      );

      const link = screen.getByText("support@anthropic.com").closest("a");
      expect(link).toHaveAttribute("href", "mailto:support@anthropic.com");
    });

    test("preserves explicit mailto links", () => {
      render(
        <MinimalMarkdown content="[support@anthropic.com](mailto:support@anthropic.com)" />
      );

      const link = screen.getByText("support@anthropic.com").closest("a");
      expect(link).toHaveAttribute("href", "mailto:support@anthropic.com");
    });

    test("does not restore hrefs removed by url sanitization", () => {
      render(<MinimalMarkdown content="[click](javascript:alert(1))" />);

      const link = screen.getByText("click").closest("a");
      expect(link).not.toHaveAttribute("href");
    });
  });

  test("renders a fenced block as a highlighted code block with a header", async () => {
    render(<MinimalMarkdown content={"```ts:src/a.ts\nconst a = 1;\n```\n"} />);

    const block = screen.getByTestId("answer-code-block");
    expect(block).toHaveTextContent("src/a.ts");
    await waitForHighlightedCode("ts");
    await waitFor(() =>
      expect(block.querySelector('span[style*="--shiki"]')).not.toBeNull()
    );
  });

  test("a custom code renderer also renders fenced code", () => {
    render(
      <MinimalMarkdown
        content={"```ts\nconst a = 1;\n```\n"}
        components={{
          code: ({ children }) => <kbd data-testid="custom">{children}</kbd>,
        }}
      />
    );

    expect(screen.getByTestId("custom")).toHaveTextContent("const a = 1;");
    expect(screen.queryByTestId("answer-code-block")).toBeNull();
  });
});

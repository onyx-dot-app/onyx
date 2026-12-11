import { render, screen } from "@tests/setup/test-utils";
import {
  ThinkingBody,
  parseThinkingSections,
} from "@/lib/timeline/components/bodies/ThinkingBody";

const MULTI_SECTION_REASONING = [
  "**Discovering Onyx's Essence**",
  "",
  "I've completed searches across internal documentation and the public web.",
  "",
  "**Structuring Onyx's Core**",
  "",
  "I've confirmed that the majority of essential information is available.",
  "",
  "My focus now is on structuring this data efficiently.",
  "",
  "**Verifying Onyx's Accuracy**",
  "",
  "I'm now cross-referencing the core details against cited sources.",
].join("\n");

describe("parseThinkingSections", () => {
  it("splits multiple bold-headed sections while keeping each section body intact", () => {
    expect(parseThinkingSections(MULTI_SECTION_REASONING)).toEqual([
      {
        heading: "Discovering Onyx's Essence",
        body: "I've completed searches across internal documentation and the public web.",
      },
      {
        heading: "Structuring Onyx's Core",
        body: "I've confirmed that the majority of essential information is available.\n\nMy focus now is on structuring this data efficiently.",
      },
      {
        heading: "Verifying Onyx's Accuracy",
        body: "I'm now cross-referencing the core details against cited sources.",
      },
    ]);
  });

  it("splits markdown headings the same way as bold headings", () => {
    const text = "## First step\n\nBody one.\n\n### Second step\n\nBody two.";
    expect(parseThinkingSections(text)).toEqual([
      { heading: "First step", body: "Body one." },
      { heading: "Second step", body: "Body two." },
    ]);
  });

  it("keeps bold text that opens a sentence inside the body", () => {
    const text = "**Note:** the user wants a list.\n\n**Next**\n\nCheck files.";
    expect(parseThinkingSections(text)).toEqual([
      { heading: null, body: "**Note:** the user wants a list." },
      { heading: "Next", body: "Check files." },
    ]);
  });

  it("keeps comments and blank lines inside fenced code blocks intact", () => {
    const text =
      "**Writing script**\n\n```python\n# add totals\nx = 1\n\nprint(x)\n```\n\nDone.";
    expect(parseThinkingSections(text)).toEqual([
      {
        heading: "Writing script",
        body: "```python\n# add totals\nx = 1\n\nprint(x)\n```\n\nDone.",
      },
    ]);
  });

  it("waits for a newline before promoting a streaming last line to a heading", () => {
    expect(parseThinkingSections("**Note:**", true)).toEqual([
      { heading: null, body: "**Note:**" },
    ]);
    expect(parseThinkingSections("**Note:**\n", true)).toEqual([
      { heading: "Note:", body: "" },
    ]);
    expect(parseThinkingSections("**Note:**", false)).toEqual([
      { heading: "Note:", body: "" },
    ]);
  });
});

describe("ThinkingBody", () => {
  it("renders every section heading with the same heading style and keeps body blocks together", () => {
    const { container } = render(
      <ThinkingBody
        content={MULTI_SECTION_REASONING}
        displayContent={MULTI_SECTION_REASONING}
        isStreaming={false}
      />
    );

    const headings = [
      screen.getByText("Discovering Onyx's Essence").closest("p"),
      screen.getByText("Structuring Onyx's Core").closest("p"),
      screen.getByText("Verifying Onyx's Accuracy").closest("p"),
    ];
    for (const heading of headings) {
      expect(heading).not.toBeNull();
      expect(heading).toHaveClass("font-secondary-action", "text-text-04");
    }

    const bodyBlocks = container.querySelectorAll("div.font-secondary-body");
    expect(bodyBlocks).toHaveLength(3);
    for (const block of bodyBlocks) {
      expect(block).toHaveClass("text-text-03");
    }
  });

  it("preserves identifiers with underscores and links in promoted headings", () => {
    const text =
      "**Checking `user_id` via [docs](https://onyx.app)**\n\nLooks good.";
    render(
      <ThinkingBody content={text} displayContent={text} isStreaming={false} />
    );

    expect(screen.getByText("user_id").tagName).toBe("CODE");
    const link = screen.getByRole("link", { name: "docs" });
    expect(link).toHaveAttribute("href", "https://onyx.app");
  });

  it("preserves numbered headings without turning them into ordered lists", () => {
    const text = "**2. Verify results**\n\nEverything matches.";
    const { container } = render(
      <ThinkingBody content={text} displayContent={text} isStreaming={false} />
    );

    expect(container.querySelector("ol")).toBeNull();
    expect(screen.getByText("2. Verify results")).toBeInTheDocument();
  });

  it("preserves loose ordered lists and reference links within a section", () => {
    const text = [
      "**Reviewing steps**",
      "",
      "1. First item",
      "",
      "1. Second item with [Onyx][1]",
      "",
      "[1]: https://onyx.app",
    ].join("\n");

    const { container } = render(
      <ThinkingBody content={text} displayContent={text} isStreaming={false} />
    );

    const lists = container.querySelectorAll("ol");
    expect(lists).toHaveLength(1);
    expect(lists[0]?.querySelectorAll("li")).toHaveLength(2);
    expect(screen.getByRole("link", { name: "Onyx" })).toHaveAttribute(
      "href",
      "https://onyx.app"
    );
  });
});

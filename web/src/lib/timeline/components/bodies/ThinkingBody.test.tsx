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
  it("splits multiple bold-headed sections and blank-line paragraphs", () => {
    expect(parseThinkingSections(MULTI_SECTION_REASONING)).toEqual([
      {
        heading: "Discovering Onyx's Essence",
        paragraphs: [
          "I've completed searches across internal documentation and the public web.",
        ],
      },
      {
        heading: "Structuring Onyx's Core",
        paragraphs: [
          "I've confirmed that the majority of essential information is available.",
          "My focus now is on structuring this data efficiently.",
        ],
      },
      {
        heading: "Verifying Onyx's Accuracy",
        paragraphs: [
          "I'm now cross-referencing the core details against cited sources.",
        ],
      },
    ]);
  });

  it("splits markdown headings the same way as bold headings", () => {
    const text = "## First step\n\nBody one.\n\n### Second step\n\nBody two.";
    expect(parseThinkingSections(text)).toEqual([
      { heading: "First step", paragraphs: ["Body one."] },
      { heading: "Second step", paragraphs: ["Body two."] },
    ]);
  });

  it("keeps bold text that opens a sentence inside the body", () => {
    const text = "**Note:** the user wants a list.\n\n**Next**\n\nCheck files.";
    expect(parseThinkingSections(text)).toEqual([
      { heading: null, paragraphs: ["**Note:** the user wants a list."] },
      { heading: "Next", paragraphs: ["Check files."] },
    ]);
  });

  it("keeps comments and blank lines inside fenced code blocks intact", () => {
    const text =
      "**Writing script**\n\n```python\n# add totals\nx = 1\n\nprint(x)\n```\n\nDone.";
    expect(parseThinkingSections(text)).toEqual([
      {
        heading: "Writing script",
        paragraphs: [
          "```python\n# add totals\nx = 1\n\nprint(x)\n```",
          "Done.",
        ],
      },
    ]);
  });

  it("waits for a newline before promoting a streaming last line to a heading", () => {
    expect(parseThinkingSections("**Note:**", true)).toEqual([
      { heading: null, paragraphs: ["**Note:**"] },
    ]);
    expect(parseThinkingSections("**Note:**\n", true)).toEqual([
      { heading: "Note:", paragraphs: [] },
    ]);
    expect(parseThinkingSections("**Note:**", false)).toEqual([
      { heading: "Note:", paragraphs: [] },
    ]);
  });
});

describe("ThinkingBody", () => {
  it("renders every section heading with the same heading style and separates paragraphs", () => {
    const { container } = render(
      <ThinkingBody
        content={MULTI_SECTION_REASONING}
        displayContent={MULTI_SECTION_REASONING}
        isStreaming={false}
      />
    );

    const headings = [
      screen.getByText("Discovering Onyx's Essence"),
      screen.getByText("Structuring Onyx's Core"),
      screen.getByText("Verifying Onyx's Accuracy"),
    ];
    for (const heading of headings) {
      expect(heading.tagName).toBe("P");
      expect(heading).toHaveClass("font-secondary-action", "text-text-04");
    }

    const paragraphs = container.querySelectorAll("p.font-secondary-body");
    expect(paragraphs).toHaveLength(4);
    for (const paragraph of paragraphs) {
      expect(paragraph).toHaveClass("text-text-03");
    }
  });
});

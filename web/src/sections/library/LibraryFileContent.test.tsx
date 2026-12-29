import { render, screen } from "@tests/setup/test-utils";
import LibraryFileContent, {
  splitMarkdownTitle,
} from "@/sections/library/LibraryFileContent";

let mockPreview: unknown;
jest.mock("@/lib/filePreview/hooks", () => ({
  useChatFilePreview: () => mockPreview,
}));

const ASK_LINK = { href: "/app" as const, onClick: jest.fn() };

const META = "Drafted by Onyx for Dana · Nov 18";

function loaded(data: object) {
  return {
    data,
    error: undefined,
    isLoading: false,
    url: "/api/chat/file/blob-1",
    retry: jest.fn(),
  };
}

describe("splitMarkdownTitle", () => {
  it("takes the first level-one heading out of the body", () => {
    expect(splitMarkdownTitle("intro\n# Title #\n\n## Part\ntext")).toEqual({
      title: "\n# Title #",
      body: "intro\n\n\n## Part\ntext",
    });
  });

  it("ignores a heading inside a code fence and deeper headings", () => {
    const text = "```\n# not a title\n```\n";
    expect(splitMarkdownTitle(text)).toEqual({ title: null, body: text });
    const tildes = "~~~\n# not a title\n~~~\n";
    expect(splitMarkdownTitle(tildes)).toEqual({ title: null, body: tildes });
    expect(splitMarkdownTitle("## Part").title).toBeNull();
  });

  it("keeps a heading with a footnote beside its note", () => {
    const text = "# Revenue[^1]\n\n[^1]: Not audited.\n";
    expect(splitMarkdownTitle(text)).toEqual({ title: null, body: text });
  });
});

describe("LibraryFileContent", () => {
  it.each([
    ["# **Overview** of [Craft](https://onyx.app)", "Overview of Craft"],
    ["# C#", "C#"],
    ["# C# ##", "C#"],
    ["# Read [the docs][1]\n\n[1]: https://docs.onyx.app", "Read the docs"],
  ])("shows the title %s with its inline Markdown", (text, name) => {
    mockPreview = loaded({
      kind: "markdown",
      name: "blog.md",
      mimeType: "text/markdown",
      text: `${text}\n\nBody`,
      size: text.length,
    });
    render(
      <LibraryFileContent
        askOnyxLink={ASK_LINK}
        fileName="blog.md"
        mimeType="text/markdown"
        storedFileId="blob-1"
        meta={META}
      />
    );
    expect(screen.getByRole("heading", { level: 1, name })).toBeVisible();
  });

  it("shows markdown as a page with no paper, with its title and meta line", () => {
    mockPreview = loaded({
      kind: "markdown",
      name: "blog.md",
      mimeType: "text/markdown",
      text: "# Introducing Craft\n\n- Spaces\n- Bots",
      size: 40,
    });
    render(
      <LibraryFileContent
        askOnyxLink={ASK_LINK}
        fileName="blog.md"
        mimeType="text/markdown"
        storedFileId="blob-1"
        meta={META}
      />
    );

    const page = screen.getByTestId("library-document-page");
    expect(screen.queryByTestId("library-file-paper")).toBeNull();
    expect(
      screen.getByRole("heading", { level: 1, name: "Introducing Craft" })
    ).toBeVisible();
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    expect(page).toHaveTextContent(META);
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
  });

  it("shows a text file as paper titled with the file name", () => {
    mockPreview = loaded({
      kind: "code",
      name: "notes.txt",
      mimeType: "text/plain",
      language: "plaintext",
      text: "first line\nsecond line",
      size: 22,
      lineCount: 2,
    });
    render(
      <LibraryFileContent
        askOnyxLink={ASK_LINK}
        fileName="notes.txt"
        mimeType="text/plain"
        storedFileId="blob-1"
        meta={META}
      />
    );

    expect(
      screen.getByRole("heading", { level: 1, name: "notes.txt" })
    ).toBeVisible();
    expect(screen.getByTestId("library-file-paper")).toHaveTextContent(
      "second line"
    );
    expect(screen.queryByText(/lines/)).toBeNull();
  });

  it("shows a card with Download and Ask Onyx for an unsupported file", () => {
    mockPreview = loaded({
      kind: "unsupported",
      name: "archive.zip",
      mimeType: "application/zip",
    });
    render(
      <LibraryFileContent
        askOnyxLink={ASK_LINK}
        fileName="archive.zip"
        mimeType="application/zip"
        storedFileId="blob-1"
        meta={META}
      />
    );

    expect(
      screen.getByText("Preview for this file type is not currently supported")
    ).toBeVisible();
    expect(screen.getByRole("link", { name: "Download File" })).toHaveAttribute(
      "href",
      "/api/chat/file/blob-1"
    );
    const ask = screen.getByRole("link", { name: "Ask Onyx" });
    expect(ask).toBeVisible();
    expect(ask).toHaveAttribute("href", ASK_LINK.href);
  });
});

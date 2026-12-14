import { act, render, screen, within } from "@tests/setup/test-utils";
import {
  PublishedFileCards,
  PublishedFilesPanelContext,
} from "@/sections/chat/PublishedFileCards";
import { fetchChatFile } from "@/lib/chat/svc";

jest.mock("@/lib/chat/svc", () => ({
  ...jest.requireActual("@/lib/chat/svc"),
  fetchChatFile: jest.fn(),
}));

const savedFile = (
  fileId: string,
  name: string,
  version: number | null,
  extra: { title?: string | null; artifactId?: string | null } = {}
) => ({
  file_id: fileId,
  name,
  title: extra.title ?? null,
  path: `/home/onyx/${name}`,
  display_path: name,
  size: 2048,
  mime_type: "text/csv",
  artifact_id:
    extra.artifactId === undefined ? `artifact-${name}` : extra.artifactId,
  version,
  thumbnail_file_id: null,
  chat_id: null,
});

test("a card says the reply created the file, its kind, and downloads it", () => {
  render(
    <PublishedFileCards
      files={[savedFile("file-1", "report.csv", 1, { title: "Q3 report" })]}
    />
  );

  const card = screen.getByRole("button", { name: "Preview report.csv" });
  expect(within(card).getByText("Q3 report")).toBeInTheDocument();
  expect(within(card).getByText("Created · Sheet")).toBeInTheDocument();
  // No size: the Files panel and the file's details show it
  expect(card.textContent).not.toMatch(/KB|bytes/);

  const download = screen.getByRole("link", { name: "Download" });
  expect(download).toHaveAttribute("href", "/api/chat/file/file-1");
  expect(download).toHaveAttribute("download", "report.csv");
  expect(within(download).queryByRole("button")).toBeNull();
});

test("a file the reply saved twice shows one card, edited, at its last version", () => {
  render(
    <PublishedFileCards
      files={[
        savedFile("file-2", "plan.md", 2),
        savedFile("file-new", "notes.md", 1),
        savedFile("file-3", "plan.md", 3),
      ]}
    />
  );

  const cards = screen.getAllByRole("button", { name: /^Preview / });
  expect(cards.map((card) => card.getAttribute("aria-label"))).toEqual([
    "Preview plan.md",
    "Preview notes.md",
  ]);
  expect(within(cards[0]!).getByText("Edited · Doc")).toBeInTheDocument();
  expect(within(cards[0]!).queryByText(/v3/)).toBeNull();
  expect(within(cards[1]!).getByText("Created · Doc")).toBeInTheDocument();
  expect(screen.getAllByRole("link", { name: "Download" })[0]).toHaveAttribute(
    "href",
    "/api/chat/file/file-3"
  );
});

test("a card shows the first page drawn when the file was saved", () => {
  render(
    <PublishedFileCards
      files={[
        {
          ...savedFile("file-deck", "deck.pptx", 1),
          thumbnail_file_id: "thumb-deck",
        },
        savedFile("file-notes", "notes.md", 1),
      ]}
    />
  );

  expect(screen.getByRole("img", { name: "deck.pptx" })).toHaveAttribute(
    "src",
    "/api/chat/file/thumb-deck"
  );
  expect(screen.queryByRole("img", { name: "notes.md" })).toBeNull();
});

test("files that show one name also show their path in the chat's folder", () => {
  const csv = (
    fileId: string,
    displayPath: string,
    title: string | null = null
  ) => ({
    file_id: fileId,
    name: displayPath.split("/").pop() ?? displayPath,
    title,
    path: displayPath.startsWith("/")
      ? displayPath
      : `/vm/sessions/chat/${displayPath}`,
    display_path: displayPath,
    size: 512,
    mime_type: "text/csv",
    artifact_id: null,
    version: null,
    thumbnail_file_id: null,
    chat_id: null,
  });
  render(
    <PublishedFileCards
      files={[
        csv("drafts", "drafts/summary.csv"),
        csv("final", "final/summary.csv"),
        csv("outside", "/tmp/onyx/summary.csv"),
        csv("unique", "drafts/report.csv"),
        // Only a title shares a name with nothing: it shows no path.
        csv("titled", "other/summary.csv", "Summary"),
      ]}
    />
  );

  const cards = screen.getAllByRole("button", { name: /^Preview / });
  ["drafts/summary.csv", "final/summary.csv", "/tmp/onyx/summary.csv"].forEach(
    (path, index) => {
      // Under the title, before the kind
      const shownPath = within(cards[index]!).getByText(path);
      expect(shownPath.parentElement?.textContent).toBe(`${path} · Sheet`);
    }
  );
  const text = cards.map((card) => card.textContent);
  expect(text.slice(0, 2).join()).not.toContain("/vm/");
  expect(text[3]).not.toContain("drafts/");
  expect(text[4]).not.toContain("other/");
});

test("a path or name that the model chose cannot reorder the rest of the line", () => {
  // U+202E reverses the text after it, up to the end of its element
  const path = "drafts/\u202Eodaerp.csv";
  const file = {
    file_id: "override",
    name: "report.\u202Evsc",
    title: "\u202EReport",
    path: `/vm/sessions/chat/${path}`,
    display_path: path,
    size: 512,
    mime_type: "text/csv",
    artifact_id: null,
    version: null,
    thumbnail_file_id: null,
    chat_id: null,
  };
  render(
    <PublishedFileCards
      files={[file, { ...file, file_id: "copy", display_path: "copy.csv" }]}
    />
  );

  const card = screen.getAllByRole("button", { name: /^Preview / })[0]!;
  expect(within(card).getByText("Report")).toBeInTheDocument();
  // The path shows in its own direction, before the kind, without controls
  const shownPath = within(card).getByText("drafts/odaerp.csv");
  expect(shownPath).toHaveAttribute("dir", "ltr");
  expect(shownPath.parentElement?.textContent).toBe("drafts/odaerp.csv · File");
  expect(card.textContent).not.toMatch(/[\u202A-\u202E\u2066-\u2069]/);
});

test("a click opens the file in the Files panel, not in a modal", () => {
  const open = jest.fn();
  const file = {
    file_id: "file-html",
    name: "report.html",
    title: null,
    path: "/home/onyx/report.html",
    display_path: "report.html",
    size: 10,
    mime_type: "text/html",
    artifact_id: null,
    version: null,
    thumbnail_file_id: null,
    chat_id: null,
  };
  render(
    <PublishedFilesPanelContext.Provider
      value={{ chatId: null, openFile: open, showFiles: jest.fn() }}
    >
      <PublishedFileCards files={[file]} />
    </PublishedFilesPanelContext.Provider>
  );

  act(() => {
    screen.getByRole("button", { name: "Preview report.html" }).click();
  });

  expect(open).toHaveBeenCalledWith(file);
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(fetchChatFile).not.toHaveBeenCalled();
});

test("without a Files panel, every file shows as a card", () => {
  const files = Array.from({ length: 7 }, (_, index) => ({
    file_id: `file-${index}`,
    name: `report-${index}.md`,
    title: null,
    path: `/home/onyx/report-${index}.md`,
    display_path: `report-${index}.md`,
    size: 8,
    mime_type: "text/markdown",
    artifact_id: null,
    version: null,
    thumbnail_file_id: null,
    chat_id: null,
  }));
  render(<PublishedFileCards files={files} />);

  expect(screen.getAllByRole("button", { name: /^Preview / })).toHaveLength(7);
  expect(screen.queryByRole("button", { name: /^View all/ })).toBeNull();
});

test("without a Files panel, a click previews the file in a modal", async () => {
  jest.mocked(fetchChatFile).mockResolvedValue(
    new Response("# Report", {
      headers: { "Content-Type": "text/markdown" },
    })
  );
  render(
    <PublishedFileCards
      files={[
        {
          file_id: "file-md",
          name: "report.md",
          title: null,
          path: "/home/onyx/report.md",
          display_path: "report.md",
          size: 8,
          mime_type: "text/markdown",
          artifact_id: null,
          version: null,
          thumbnail_file_id: null,
          chat_id: null,
        },
      ]}
    />
  );

  await act(async () => {
    screen.getByRole("button", { name: "Preview report.md" }).click();
  });

  expect(await screen.findByRole("dialog")).toBeInTheDocument();
  expect(fetchChatFile).toHaveBeenCalledWith(
    "file-md",
    "original",
    expect.any(AbortSignal)
  );
});

test("a card and its preview show the name without its bidi controls", async () => {
  jest.mocked(fetchChatFile).mockResolvedValue(
    new Response("<h1>Photo</h1>", {
      headers: {
        "Content-Type": "text/html",
        "Content-Disposition":
          "attachment; filename*=UTF-8''photo.%E2%80%AEgpj",
      },
    })
  );
  render(
    <PublishedFileCards
      files={[
        {
          file_id: "file-1",
          name: "photo.\u202Egpj",
          title: null,
          path: "/home/onyx/photo.gpj",
          display_path: "photo.gpj",
          size: 512,
          mime_type: "image/jpeg",
          artifact_id: null,
          version: null,
          thumbnail_file_id: null,
          chat_id: null,
        },
      ]}
    />
  );

  expect(screen.getByText("File")).toBeInTheDocument();
  await act(async () => {
    screen.getByRole("button", { name: "Preview photo.gpj" }).click();
  });
  const dialog = await screen.findByRole("dialog");
  expect(dialog).toHaveTextContent("photo.gpj");
  expect(dialog.textContent).not.toContain("\u202E");
});

test("another chat's files all show as cards, as the Files list leaves them out", () => {
  const file = (index: number, chatId: string) => ({
    file_id: `${chatId}-file-${index}`,
    name: `${chatId}-${index}.md`,
    title: null,
    path: `/home/onyx/${chatId}-${index}.md`,
    display_path: `${chatId}-${index}.md`,
    size: 8,
    mime_type: "text/markdown",
    artifact_id: null,
    version: null,
    thumbnail_file_id: null,
    chat_id: chatId,
  });
  const otherChat = Array.from({ length: 6 }, (_, index) => file(index, "b"));
  const thisChat = Array.from({ length: 7 }, (_, index) => file(index, "a"));
  render(
    <PublishedFilesPanelContext.Provider
      value={{ chatId: "a", openFile: jest.fn(), showFiles: jest.fn() }}
    >
      <PublishedFileCards files={[...otherChat, ...thisChat]} />
    </PublishedFilesPanelContext.Provider>
  );

  const shown = screen
    .getAllByRole("button", { name: /^Preview / })
    .map((card) => card.getAttribute("aria-label"));
  expect(shown).toEqual([
    ...otherChat.map((other) => `Preview ${other.name}`),
    ...thisChat.slice(0, 5).map((own) => `Preview ${own.name}`),
  ]);
  expect(screen.getByRole("button", { name: /^View all/ })).toHaveTextContent(
    "7"
  );
});

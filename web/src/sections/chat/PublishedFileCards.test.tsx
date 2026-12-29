import {
  act,
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { mutate } from "swr";
import { SWR_KEYS } from "@/lib/swr-keys";

import { PublishedFileCards } from "@/sections/chat/PublishedFileCards";
import { PublishedFilesPanelContext } from "@/lib/chat/filesPanel";
import { fetchChatFile } from "@/lib/chat/svc";
import type { LibraryFileView } from "@/lib/library/types";
import {
  cacheLoadedArtifactFiles,
  type ChatArtifactFile,
  NO_LOADED_PUBLISHED_FILES,
  startChatLoad,
} from "@/lib/chat/publishedFiles";

jest.mock("@/lib/chat/svc", () => ({
  ...jest.requireActual("@/lib/chat/svc"),
  fetchChatFile: jest.fn(),
}));

const mockToastSuccess = jest.fn();
const mockToastError = jest.fn();
jest.mock("@opal/layouts", () => ({
  ...jest.requireActual<typeof import("@opal/layouts")>("@opal/layouts"),
  toast: {
    success: (...args: unknown[]) => mockToastSuccess(...args),
    error: (...args: unknown[]) => mockToastError(...args),
    dismiss: jest.fn(),
  },
}));

const mockPrefetch = jest.fn();
const mockGo = jest.fn();
jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  useNavigation: () => ({
    go: mockGo,
    prefetch: mockPrefetch,
    linkTo: (href: string) => ({ href, onClick: jest.fn() }),
  }),
}));

let mockLibraryEnabled = true;
jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => ({ library_enabled: mockLibraryEnabled }),
}));

const mockLibraryFiles = new Map<string, LibraryFileView>();
jest.mock("@/lib/library/hooks", () => ({
  useLibraryDrives: () => ({
    root: { id: "root-1" },
    isLoading: false,
    error: undefined,
  }),
  usePrefetchLibraryFilePage: jest.requireActual<
    typeof import("@/lib/library/hooks")
  >("@/lib/library/hooks").usePrefetchLibraryFilePage,
}));

/** The artifact route: each file with its Library file, if it has one. */
function artifactReads(): string[] {
  const reads: string[] = [];
  jest.spyOn(global, "fetch").mockImplementation(async (input) => {
    const url = String(input);
    reads.push(url);
    const id = url.split("/").pop() ?? "";
    return new Response(
      JSON.stringify({ library: mockLibraryFiles.get(id) ?? null }),
      { status: 200, headers: { "Content-Type": "application/json" } }
    );
  });
  return reads;
}

afterEach(() => {
  jest.useRealTimers();
  mockPrefetch.mockClear();
  mockGo.mockClear();
  mockToastSuccess.mockClear();
  mockToastError.mockClear();
  mockLibraryFiles.clear();
  mockLibraryEnabled = true;
  jest.restoreAllMocks();
});

const ARTIFACT_ID = "0b8f1c2e-5d4a-4c1b-9a7e-3f2d1c0b9a8e";

function libraryFile(name: string): LibraryFileView {
  return {
    id: ARTIFACT_ID,
    name,
    folder_id: "folder-1",
    newest_version: 2,
    file_id: "blob-2",
    size: 2048,
    mime_type: "text/csv",
    updated_at: "2026-11-01T12:00:00Z",
    searchable: true,
    breadcrumb: [
      { id: "root-1", name: "root" },
      { id: "folder-1", name: "Planning" },
    ],
    origin_chat_id: null,
    origin_chat_owned: false,
  };
}

function libraryCardFile(artifactId: string | null) {
  return {
    file_id: "file-1",
    name: "draft.csv",
    title: "Draft",
    path: "/home/onyx/draft.csv",
    display_path: "draft.csv",
    size: 2048,
    mime_type: "text/csv",
    artifact_id: artifactId,
    version: 1,
    thumbnail_file_id: null,
    chat_id: null,
  };
}

test("a Library file's card shows its current name and folder, and links to its page", async () => {
  mockLibraryFiles.set(ARTIFACT_ID, libraryFile("final.csv"));
  const reads = artifactReads();
  render(<PublishedFileCards files={[libraryCardFile(ARTIFACT_ID)]} />);

  const card = await screen.findByRole("button", { name: "Preview final.csv" });
  expect(within(card).getByText("final.csv")).toBeInTheDocument();
  expect(
    within(card).getByText(/^My files › Planning · CSV · 2/)
  ).toBeInTheDocument();
  expect(card.textContent).not.toContain("Draft");
  expect(
    within(card).getByRole("link", { name: "Open in Library" })
  ).toHaveAttribute("href", `/app/library/files/${ARTIFACT_ID}`);
  // The card, its location and its link share one read.
  expect(reads).toEqual([`/api/chat/artifacts/${ARTIFACT_ID}`]);
});

test("a card reads its Library file from the chat's load, with no request of its own", async () => {
  const id = "5e0c3a9d-2b1f-4c7e-8d6a-9f1e2d3c4b5a";
  const loaded: ChatArtifactFile = {
    ...libraryCardFile(id),
    access: "owner",
    chat_id: "chat-1",
    library: { ...libraryFile("loaded.csv"), id },
  };
  const reads = artifactReads();
  jest.useFakeTimers();
  cacheLoadedArtifactFiles(
    { artifact_files: [loaded] },
    NO_LOADED_PUBLISHED_FILES,
    startChatLoad(undefined)
  );
  // The app's cache, which the chat load fills.
  render(<PublishedFileCards files={[libraryCardFile(id)]} />, {
    swrConfig: { provider: undefined },
  });

  const card = await screen.findByRole("button", {
    name: "Preview loaded.csv",
  });
  expect(
    within(card).getByText(/^My files › Planning · CSV · 2/)
  ).toBeInTheDocument();
  // SWR revalidates a cached read on the frame after mount.
  act(() => {
    jest.runOnlyPendingTimers();
  });
  expect(reads).toEqual([]);
});

test("pointing at Library cards loads each file's page ahead once", async () => {
  const user = setupUser();
  // Ids of their own: the app prefetches a page once in its life.
  const pointedId = "2d4b6f8a-1c3e-4a5b-9c7d-5e6f7a8b9c0d";
  const otherId = "1c9a2d3f-6e5b-4d2c-8b8f-4a3e2d1c0b9f";
  mockLibraryFiles.set(pointedId, {
    ...libraryFile("final.csv"),
    id: pointedId,
  });
  mockLibraryFiles.set(otherId, { ...libraryFile("other.csv"), id: otherId });
  artifactReads();
  render(
    <PublishedFileCards
      files={[
        libraryCardFile(pointedId),
        { ...libraryCardFile(otherId), file_id: "file-2" },
      ]}
    />
  );
  const card = await screen.findByRole("button", { name: "Preview final.csv" });
  // Rendering prefetches nothing.
  expect(mockPrefetch).not.toHaveBeenCalled();

  await user.hover(card);
  await user.unhover(card);
  await user.hover(card);
  await user.hover(within(card).getByRole("link", { name: "Open in Library" }));

  expect(mockPrefetch).toHaveBeenCalledTimes(1);
  expect(mockPrefetch).toHaveBeenCalledWith(`/app/library/files/${pointedId}`);
});

test("a card falls back to the chat's values without a Library file", async () => {
  // The read gave no file, or the artifact is not an id.
  const reads = artifactReads();
  render(<PublishedFileCards files={[libraryCardFile(ARTIFACT_ID)]} />);
  render(<PublishedFileCards files={[libraryCardFile("artifact-report")]} />);
  await act(async () => {});

  const cards = screen.getAllByRole("button", { name: "Preview draft.csv" });
  expect(cards).toHaveLength(2);
  for (const card of cards) {
    expect(within(card).getByText("Draft")).toBeInTheDocument();
    expect(
      within(card).queryByRole("link", { name: "Open in Library" })
    ).toBeNull();
  }
  expect(reads).toEqual([`/api/chat/artifacts/${ARTIFACT_ID}`]);
});

test("a Library file's card shows the size of the version that it downloads", async () => {
  mockLibraryFiles.set(ARTIFACT_ID, {
    ...libraryFile("final.csv"),
    size: 9_000_000,
  });
  artifactReads();
  render(<PublishedFileCards files={[libraryCardFile(ARTIFACT_ID)]} />);

  const card = await screen.findByRole("button", { name: "Preview final.csv" });
  expect(within(card).getByText(/CSV · 2/)).toBeInTheDocument();
});

test("a card whose Library file was deleted meanwhile falls back to the chat's values", async () => {
  const id = "7d1e2f3a-2b1f-4c7e-8d6a-9f1e2d3c4b5a";
  mockLibraryFiles.set(id, { ...libraryFile("gone.csv"), id });
  artifactReads();
  render(<PublishedFileCards files={[libraryCardFile(id)]} />, {
    swrConfig: { provider: undefined },
  });
  await screen.findByRole("button", { name: "Preview gone.csv" });

  jest
    .spyOn(global, "fetch")
    .mockImplementation(async () => new Response("{}", { status: 404 }));
  await act(async () => {
    await mutate(SWR_KEYS.chatArtifact(id, null)).catch(() => {});
  });

  expect(
    await screen.findByRole("button", { name: "Preview draft.csv" })
  ).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "Open in Library" })).toBeNull();
});

/**
 * The artifact route and the save route of a file that only its chat holds.
 * A save puts the file in the Library, and later reads show it there.
 * `saveStatus` other than 200 refuses the save.
 */
function chatFileRoutes(id: string, saveStatus = 200): string[] {
  const requests: string[] = [];
  let saved: LibraryFileView | null = null;
  jest.spyOn(global, "fetch").mockImplementation(async (input, init) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    requests.push(`${method} ${url}`);
    const json = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), {
        status,
        headers: { "Content-Type": "application/json" },
      });
    if (method === "POST" && url === `/api/library/files/${id}/save`) {
      if (saveStatus !== 200)
        return json({ detail: "The file was not found." }, saveStatus);
      saved = { ...libraryFile("draft (2).csv"), id };
      return json(saved);
    }
    return json({
      ...libraryCardFile(id),
      access: "owner",
      chat_id: "chat-1",
      library: saved,
    });
  });
  return requests;
}

test("a file that only the chat holds saves to the Library, then opens in the Library", async () => {
  const user = setupUser();
  const id = "7a3c9e1b-4d2f-4b8a-9c6e-2f1a0b9c8d7e";
  const requests = chatFileRoutes(id);
  // The app's cache, which the save's revalidation reaches.
  render(<PublishedFileCards files={[libraryCardFile(id)]} />, {
    swrConfig: { provider: undefined },
  });

  const card = await screen.findByRole("button", { name: "Preview draft.csv" });
  const save = await within(card).findByRole("button", {
    name: "Save to Library",
  });
  expect(
    within(card).queryByRole("link", { name: "Open in Library" })
  ).toBeNull();

  await user.click(save);

  const open = await within(card).findByRole("link", {
    name: "Open in Library",
  });
  expect(open).toHaveAttribute("href", `/app/library/files/${id}`);
  expect(
    within(card).queryByRole("button", { name: "Save to Library" })
  ).toBeNull();
  expect(requests).toEqual([
    `GET /api/chat/artifacts/${id}`,
    `POST /api/library/files/${id}/save`,
    `GET /api/chat/artifacts/${id}`,
  ]);
  // The toast names the file as the save named it, and opens its page.
  expect(mockToastSuccess).toHaveBeenCalledWith(
    "Saved draft (2).csv to the Library",
    expect.anything()
  );
  const options = mockToastSuccess.mock.calls[0]?.[1] as {
    action: { label: string; onClick: () => void };
  };
  expect(options.action.label).toBe("Open in Library");
  options.action.onClick();
  expect(mockGo).toHaveBeenCalledWith(`/app/library/files/${id}`);
});

test("a refused save shows the reason and keeps Save to Library", async () => {
  const user = setupUser();
  const id = "8b4d0f2c-5e3a-4c9b-8d7f-3a2b1c0d9e8f";
  chatFileRoutes(id, 404);
  render(<PublishedFileCards files={[libraryCardFile(id)]} />);
  const card = await screen.findByRole("button", { name: "Preview draft.csv" });

  await user.click(
    await within(card).findByRole("button", { name: "Save to Library" })
  );

  await waitFor(() =>
    expect(mockToastError).toHaveBeenCalledWith("The file was not found.")
  );
  expect(
    within(card).getByRole("button", { name: "Save to Library" })
  ).toBeEnabled();
  expect(mockToastSuccess).not.toHaveBeenCalled();
});

test("another user's chat file has no Save to Library", async () => {
  const id = "9c5e1a3d-6f4b-4dac-9e8a-4b3c2d1e0f9a";
  jest.spyOn(global, "fetch").mockImplementation(
    async () =>
      new Response(
        JSON.stringify({
          ...libraryCardFile(id),
          access: "chat_reader",
          chat_id: "chat-1",
          library: null,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      )
  );
  render(<PublishedFileCards files={[libraryCardFile(id)]} />);
  await act(async () => {});

  const card = screen.getByRole("button", { name: "Preview draft.csv" });
  expect(
    within(card).queryByRole("button", { name: "Save to Library" })
  ).toBeNull();
});

test("a card shows the title, type and size, and downloads the file", () => {
  render(
    <PublishedFileCards
      files={[
        {
          file_id: "file-1",
          name: "report.csv",
          title: "Q3 report",
          path: "/home/onyx/report.csv",
          display_path: "/home/onyx/report.csv",
          size: 2048,
          mime_type: "text/csv",
          artifact_id: "artifact-report",
          version: 1,
          thumbnail_file_id: null,
          chat_id: null,
        },
        {
          file_id: "file-2",
          name: "report.csv",
          title: null,
          path: "/home/onyx/report.csv",
          display_path: "/home/onyx/report.csv",
          size: 512,
          mime_type: "text/csv",
          artifact_id: "artifact-report",
          version: 2,
          thumbnail_file_id: null,
          chat_id: null,
        },
      ]}
    />
  );

  const cards = screen.getAllByRole("button", { name: "Preview report.csv" });
  expect(cards).toHaveLength(2);
  expect(within(cards[0]!).getByText("Q3 report")).toBeInTheDocument();
  expect(within(cards[0]!).getByText(/^CSV · 2/)).toBeInTheDocument();
  expect(within(cards[1]!).getByText("report.csv")).toBeInTheDocument();
  expect(within(cards[1]!).getByText(/^CSV · 512/)).toBeInTheDocument();

  const downloads = screen.getAllByRole("link", { name: "Download" });
  expect(downloads[0]).toHaveAttribute("href", "/api/chat/file/file-1");
  expect(downloads[0]).toHaveAttribute("download", "report.csv");
  expect(downloads[1]).toHaveAttribute("href", "/api/chat/file/file-2");
  for (const download of downloads) {
    expect(within(download).queryByRole("button")).toBeNull();
  }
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
      // Under the title, before the type and size
      const shownPath = within(cards[index]!).getByText(path);
      expect(shownPath.parentElement?.textContent).toMatch(
        new RegExp(`^${path} · CSV · 512`)
      );
    }
  );
  const text = cards.map((card) => card.textContent);
  expect(text.slice(0, 2).join()).not.toContain("/vm/");
  expect(text[3]).not.toContain("drafts/");
  expect(text[4]).not.toContain("other/");
});

test("a path or name that the model chose cannot reorder the type and size", () => {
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
  // The path shows in its own direction, before the type and size, without
  // controls
  const shownPath = within(card).getByText("drafts/odaerp.csv");
  expect(shownPath).toHaveAttribute("dir", "ltr");
  expect(shownPath.parentElement?.textContent).toMatch(
    /^drafts\/odaerp\.csv · VSC · 512/
  );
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

  expect(screen.getByText(/^GPJ · 512/)).toBeInTheDocument();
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

test("a deployment without the Library has no Save to Library", async () => {
  mockLibraryEnabled = false;
  const id = "1d6f2b4e-7a5c-4ebd-8f9b-5c4d3e2f1a0b";
  const requests = chatFileRoutes(id);
  render(<PublishedFileCards files={[libraryCardFile(id)]} />);
  const card = await screen.findByRole("button", { name: "Preview draft.csv" });
  await waitFor(() =>
    expect(requests).toContain(`GET /api/chat/artifacts/${id}`)
  );
  await act(async () => {});
  expect(
    within(card).queryByRole("button", { name: "Save to Library" })
  ).toBeNull();
});

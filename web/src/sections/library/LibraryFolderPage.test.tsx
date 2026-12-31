import {
  act,
  fireEvent,
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import LibraryFolderPage from "@/sections/library/LibraryFolderPage";
import { FetchError } from "@/lib/fetcher";
import {
  EMPTY_LIBRARY_TABS,
  getLibraryTabs,
  openFileTab,
  resetLibraryTabsStore,
  selectLibraryTabsUser,
  updateLibraryTabs,
  type LibraryTabsState,
} from "@/lib/library/tabs";
import type {
  LibraryChild,
  LibraryFolderView,
  PaginatedReturnLibraryChild,
} from "@/lib/library/types";

const mockGo = jest.fn();
const mockNavigation = {
  go: mockGo,
  linkTo: (href: string) => ({ href, onClick: jest.fn() }),
};
jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  // Stable, like the real memoized hook.
  useNavigation: () => mockNavigation,
}));

jest.mock("@/lib/sidebar/hooks", () => ({
  useNewSessionLink: () => (userPrompt?: string) => ({
    href: userPrompt
      ? `/app?${new URLSearchParams({ "user-prompt": userPrompt })}`
      : "/app",
    onClick: jest.fn(),
  }),
}));

// What Ask Onyx reads for a row's file; null fails the read.
let mockFetchedFile: object | null = null;
jest.mock("@/lib/fetcher", () => ({
  ...jest.requireActual("@/lib/fetcher"),
  errorHandlingFetcher: () =>
    mockFetchedFile
      ? Promise.resolve(mockFetchedFile)
      : Promise.reject(new Error("no file")),
}));

let mockIsMobile = false;
jest.mock("@/hooks/useScreenSize", () => ({
  __esModule: true,
  default: () => ({ isMobile: mockIsMobile }),
}));

const mockUploadFiles = jest.fn();
jest.mock("@/sections/library/useLibraryUploads", () => ({
  UploadTraySpacer: () => null,
  useLibraryUploads: () => ({
    upload: (...args: unknown[]) => mockUploadFiles(...args),
  }),
}));

const mockCreateFolder = jest.fn();
const mockRevalidate = jest.fn();
const mockPatchItem = jest.fn();
const mockDeleteItems = jest.fn();
jest.mock("@/lib/library/api", () => ({
  createFolder: (...args: unknown[]) => mockCreateFolder(...args),
  revalidateLibrary: (...args: unknown[]) => mockRevalidate(...args),
  patchItem: (...args: unknown[]) => mockPatchItem(...args),
  deleteLibraryItems: (...args: unknown[]) => mockDeleteItems(...args),
}));

const mockToastSuccess = jest.fn();
const mockToastError = jest.fn();
const mockToastDismiss = jest.fn();
jest.mock("@opal/layouts", () => ({
  ...jest.requireActual<typeof import("@opal/layouts")>("@opal/layouts"),
  toast: {
    success: (...args: unknown[]) => mockToastSuccess(...args),
    error: (...args: unknown[]) => mockToastError(...args),
    dismiss: (...args: unknown[]) => mockToastDismiss(...args),
  },
}));

const ROOT: LibraryFolderView = {
  id: "root-1",
  name: "My files",
  is_root: true,
  parent_id: null,
  searchable: true,
  breadcrumb: [{ id: "root-1", name: "My files" }],
};
const SUB_ID = "0b8f1c2e-5d4a-4c1b-9a7e-3f2d1c0b9a8e";
const SUB: LibraryFolderView = {
  ...ROOT,
  id: SUB_ID,
  name: "Reports",
  is_root: false,
  parent_id: "root-1",
  breadcrumb: [
    { id: "root-1", name: "My files" },
    { id: SUB_ID, name: "Reports" },
  ],
};
const CHILD_FOLDER: LibraryChild = {
  kind: "folder",
  id: "child-1",
  name: "Q4",
  updated_at: "2026-11-01T12:00:00Z",
  size: null,
  mime_type: null,
  file_id: null,
  searchable: true,
  location: [],
  thumbnail_file_id: null,
  newest_version: null,
  newest_made_by_onyx: false,
  newest_author: null,
};

function childFile(id: string, name: string): LibraryChild {
  return {
    ...CHILD_FOLDER,
    kind: "file",
    id,
    name,
    size: 10,
    mime_type: "text/plain",
    file_id: `stored-${id}`,
  };
}

let mockFolder: LibraryFolderView | undefined;
let mockFolderError: Error | undefined;
let mockDrivesError: Error | undefined;
const mockFolderRefresh = jest.fn();
const mockDrivesRefresh = jest.fn();
const mockFolderIds: (string | null)[] = [];
let mockChildren: PaginatedReturnLibraryChild = { items: [], total_items: 0 };
let mockFoldersComplete = true;
let mockSearch: PaginatedReturnLibraryChild = { items: [], total_items: 0 };
jest.mock("@/lib/library/hooks", () => ({
  useCurrentLibraryView: () => "myFiles",
  useLibraryNameSearch: jest.requireActual<
    typeof import("@/lib/library/hooks")
  >("@/lib/library/hooks").useLibraryNameSearch,
  useLibrarySearch: () => ({
    data: mockSearch,
    isLoading: false,
    error: undefined,
  }),
  useLibrarySubfolders: () => ({
    folders: mockChildren.items.filter((row) => row.kind === "folder"),
    complete: mockFoldersComplete,
    isLoading: false,
  }),
  useLibraryDrives: () => ({
    root: mockDrivesError ? undefined : ROOT,
    isLoading: false,
    error: mockDrivesError,
    refresh: mockDrivesRefresh,
  }),
  useLibraryFolder: (id: string | null) => {
    mockFolderIds.push(id);
    return {
      data: id && !mockFolderError ? mockFolder : undefined,
      isLoading: false,
      error: id ? mockFolderError : undefined,
      refresh: mockFolderRefresh,
    };
  },
  // The server's `kind` filter.
  useLibraryChildren: (_id: string | null, query: { kind?: string }) => {
    const items = mockChildren.items.filter(
      (row) => !query.kind || row.kind === query.kind
    );
    return {
      data: { items, total_items: items.length },
      isLoading: false,
      error: undefined,
    };
  },
}));

beforeEach(() => {
  mockGo.mockReset();
  mockUploadFiles.mockReset();
  mockCreateFolder.mockReset();
  mockRevalidate.mockReset().mockResolvedValue([]);
  mockPatchItem.mockReset();
  mockDeleteItems.mockReset().mockResolvedValue([]);
  mockToastSuccess.mockReset().mockReturnValue("toast-1");
  mockToastError.mockReset();
  mockToastDismiss.mockReset();
  mockFolder = undefined;
  mockFolderError = undefined;
  mockDrivesError = undefined;
  mockFolderRefresh.mockReset().mockResolvedValue(undefined);
  mockDrivesRefresh.mockReset().mockResolvedValue(undefined);
  mockFolderIds.length = 0;
  mockChildren = { items: [], total_items: 0 };
  mockFoldersComplete = true;
  mockSearch = { items: [], total_items: 0 };
  mockIsMobile = false;
});

describe("LibraryFolderPage", () => {
  it("offers Upload files in the New menu", async () => {
    mockFolder = SUB;
    const user = setupUser();
    render(<LibraryFolderPage folderId={SUB_ID} />);

    await user.click(await screen.findByTestId("library-new"));
    expect(
      await screen.findByRole("menuitem", { name: "Upload files" })
    ).toBeInTheDocument();
    await user.keyboard("{Escape}");

    const file = new File(["hi"], "notes.txt", { type: "text/plain" });
    await user.upload(screen.getByLabelText("Upload files"), file);
    await waitFor(() =>
      expect(mockUploadFiles).toHaveBeenCalledWith(SUB_ID, [file])
    );
  });

  it("shows the drop target while files are dragged over the page", async () => {
    mockFolder = SUB;
    render(<LibraryFolderPage folderId={SUB_ID} />);
    await screen.findByTestId("library-new");
    expect(screen.queryByTestId("library-drop-zone")).toBeNull();

    const drag = (type: string) => {
      const event = new Event(type, { bubbles: true });
      Object.defineProperty(event, "dataTransfer", {
        value: { types: ["Files"] },
      });
      act(() => {
        window.dispatchEvent(event);
      });
    };
    drag("dragenter");
    expect(screen.getByTestId("library-drop-zone")).toBeInTheDocument();
    drag("dragleave");
    expect(screen.queryByTestId("library-drop-zone")).toBeNull();
  });

  it("shows the My files empty state and creates a folder", async () => {
    mockCreateFolder.mockResolvedValue({ ...SUB, id: "new-1", name: "Plans" });
    const user = setupUser();
    render(<LibraryFolderPage folderId={null} />);

    expect(await screen.findByText("No files yet")).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Ask Onyx to make something" })
    ).toHaveAttribute(
      "href",
      `/app?${new URLSearchParams({
        "user-prompt": "Make a document and save it in my Library: ",
      })}`
    );

    await user.click(screen.getByTestId("library-new"));
    await user.click(
      await screen.findByRole("menuitem", { name: "New folder" })
    );
    const dialog = await screen.findByRole("dialog");
    await user.type(
      within(dialog).getByPlaceholderText("Name the folder"),
      "Plans"
    );
    await user.click(within(dialog).getByRole("button", { name: "Create" }));

    expect(mockCreateFolder).toHaveBeenCalledWith("root-1", "Plans");
    expect(mockRevalidate).toHaveBeenCalled();
  });

  it("shows the backend reason when the folder cannot be created", async () => {
    mockCreateFolder.mockRejectedValue(new Error("boom"));
    const user = setupUser();
    render(<LibraryFolderPage folderId={null} />);

    await user.click(await screen.findByRole("button", { name: "New folder" }));
    const dialog = await screen.findByRole("dialog");
    await user.type(
      within(dialog).getByPlaceholderText("Name the folder"),
      "x"
    );
    await user.click(within(dialog).getByRole("button", { name: "Create" }));

    expect(
      await within(dialog).findByText("The folder could not be created.")
    ).toBeInTheDocument();
  });

  it("opens a child folder and goes back to My files with the breadcrumb", async () => {
    mockFolder = SUB;
    mockChildren = { items: [CHILD_FOLDER], total_items: 1 };
    const user = setupUser();
    render(<LibraryFolderPage folderId={SUB_ID} />);

    expect(
      await screen.findByRole("link", { name: "Open Q4" })
    ).toHaveAttribute("href", "/app/library/folders/child-1");

    const breadcrumb = screen.getByTestId("library-breadcrumb");
    await user.click(
      within(breadcrumb).getByRole("button", { name: "My files" })
    );
    expect(mockGo).toHaveBeenLastCalledWith("/app/library/my-files");
  });

  it("shows the path as the title of a folder below My files", async () => {
    mockFolder = SUB;
    render(<LibraryFolderPage folderId={SUB_ID} />);

    const breadcrumb = await screen.findByTestId("library-breadcrumb");
    const title = within(breadcrumb).getByRole("heading", {
      level: 1,
      name: "Reports",
    });
    expect(title.closest("[aria-current]")).toHaveAttribute(
      "aria-current",
      "page"
    );
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  });

  it("shows folders as tiles over a list of the files", async () => {
    mockChildren = {
      items: [CHILD_FOLDER, childFile("f1", "draft.txt")],
      total_items: 2,
    };
    render(<LibraryFolderPage folderId={null} />);

    expect(await screen.findAllByTestId("library-folder-tile")).toHaveLength(1);
    expect(
      screen.getByRole("heading", { level: 2, name: "Files" })
    ).toBeInTheDocument();
    expect(
      screen.getByRole("row", { name: "Open draft.txt" })
    ).toBeInTheDocument();
    expect(screen.queryByRole("row", { name: "Open Q4" })).toBeNull();
  });

  it("shows only the tiles when the folder has no files", async () => {
    mockChildren = { items: [CHILD_FOLDER], total_items: 1 };
    render(<LibraryFolderPage folderId={null} />);

    await screen.findByTestId("library-folder-tile");
    expect(screen.queryByText("No files yet")).toBeNull();
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("lists the folders with the files when there are too many for tiles", async () => {
    mockFoldersComplete = false;
    mockChildren = {
      items: [CHILD_FOLDER, childFile("f1", "draft.txt")],
      total_items: 2,
    };
    render(<LibraryFolderPage folderId={null} />);

    expect(
      await screen.findByRole("row", { name: "Open Q4" })
    ).toBeInTheDocument();
    expect(screen.queryByTestId("library-folder-tile")).toBeNull();
  });

  it("opens a tile's menu with a right-click", async () => {
    mockChildren = { items: [CHILD_FOLDER], total_items: 1 };
    render(<LibraryFolderPage folderId={null} />);

    fireEvent.contextMenu(await screen.findByTestId("library-folder-tile"));
    expect(
      await screen.findByRole("menuitem", { name: "Rename" })
    ).toBeInTheDocument();
  });

  it("searches the whole Library, and a folder result ends the search", async () => {
    mockFolder = SUB;
    mockSearch = {
      items: [{ ...CHILD_FOLDER, id: "far-1", name: "Far away" }],
      total_items: 1,
    };
    const user = setupUser();
    render(<LibraryFolderPage folderId={SUB_ID} />);

    const search = await screen.findByRole("searchbox", {
      name: "Search names in Library",
    });
    await user.type(search, "far");
    await user.click(await screen.findByLabelText("Open Far away"));

    expect(mockGo).toHaveBeenLastCalledWith("/app/library/folders/far-1");
    expect(search).toHaveValue("");
    expect(screen.queryByTestId("library-results-heading")).toBeNull();
  });

  it("shows no breadcrumb on My files", async () => {
    render(<LibraryFolderPage folderId={null} />);
    await screen.findByText("No files yet");
    expect(screen.queryByTestId("library-breadcrumb")).toBeNull();
  });

  it("shows the view switch only on a phone", async () => {
    mockFolder = SUB;
    const { unmount } = render(<LibraryFolderPage folderId={SUB_ID} />);
    await screen.findByText("This folder is empty");
    expect(screen.queryByTestId("library-view-switch")).toBeNull();
    unmount();

    mockIsMobile = true;
    render(<LibraryFolderPage folderId={SUB_ID} />);
    const views = await screen.findByTestId("library-view-switch");
    expect(
      within(views).getByRole("tab", { name: "My files", selected: true })
    ).toBeInTheDocument();
    expect(within(views).queryByRole("tab", { name: "Trash" })).toBeNull();
  });

  it("names the folder in the browser tab", async () => {
    mockFolder = SUB;
    render(<LibraryFolderPage folderId={SUB_ID} />);
    await screen.findByText("This folder is empty");
    expect(document.title).toMatch(/^Reports \| /);
  });
});

describe("LibraryFolderPage item actions", () => {
  it("renames a file from its row menu", async () => {
    mockFolder = SUB;
    mockChildren = { items: [childFile("f1", "draft.txt")], total_items: 1 };
    mockPatchItem.mockResolvedValue({});
    const user = setupUser();
    render(<LibraryFolderPage folderId={SUB_ID} />);

    await user.click(
      await screen.findByRole("button", { name: "More for draft.txt" })
    );
    await user.click(await screen.findByRole("menuitem", { name: "Rename" }));
    const dialog = await screen.findByRole("dialog");
    const input = within(dialog).getByRole("textbox");
    await user.clear(input);
    await user.type(input, "final.txt");
    await user.click(within(dialog).getByRole("button", { name: "Rename" }));

    expect(mockPatchItem).toHaveBeenCalledWith(
      { kind: "file", id: "f1", name: "draft.txt" },
      { name: "final.txt" }
    );
    expect(mockRevalidate).toHaveBeenCalledWith(["f1"], { allFiles: false });
  });

  it("asks Onyx about a file from its row menu, in a new chat", async () => {
    mockFetchedFile = null;
    mockFolder = SUB;
    mockChildren = { items: [childFile("f1", "draft.txt")], total_items: 1 };
    const user = setupUser();
    render(<LibraryFolderPage folderId={SUB_ID} />);

    await user.click(
      await screen.findByRole("button", { name: "More for draft.txt" })
    );
    await user.click(await screen.findByRole("menuitem", { name: "Ask Onyx" }));

    // A file with no chat of the user's starts one with the file, and no
    // prompt.
    await waitFor(() => expect(mockGo).toHaveBeenCalled());
    const href = new URL(mockGo.mock.lastCall?.[0], "http://localhost");
    expect(href.pathname).toBe("/app");
    expect(Object.fromEntries(href.searchParams)).toEqual({
      artifactId: "f1",
    });
  });

  it("asks Onyx about a file in the user's chat that made it", async () => {
    mockFolder = SUB;
    mockChildren = { items: [childFile("f1", "draft.txt")], total_items: 1 };
    mockFetchedFile = {
      id: "f1",
      name: "draft.txt",
      origin_chat_id: "chat-9",
      origin_chat_owned: true,
    };
    const user = setupUser();
    render(<LibraryFolderPage folderId={SUB_ID} />);

    await user.click(
      await screen.findByRole("button", { name: "More for draft.txt" })
    );
    await user.click(await screen.findByRole("menuitem", { name: "Ask Onyx" }));

    await waitFor(() => expect(mockGo).toHaveBeenCalled());
    const href = new URL(mockGo.mock.lastCall?.[0], "http://localhost");
    expect(Object.fromEntries(href.searchParams)).toEqual({
      chatId: "chat-9",
      artifactId: "f1",
    });
  });

  it("offers Ask Onyx for a file only, not a folder", async () => {
    mockFolder = SUB;
    mockChildren = { items: [CHILD_FOLDER], total_items: 1 };
    const user = setupUser();
    render(<LibraryFolderPage folderId={SUB_ID} />);

    await user.click(
      await screen.findByRole("button", {
        name: `More for ${CHILD_FOLDER.name}`,
      })
    );
    await screen.findByRole("menuitem", { name: "Rename" });
    expect(screen.queryByRole("menuitem", { name: "Ask Onyx" })).toBeNull();
  });

  it("turns search off from the row menu", async () => {
    mockFolder = SUB;
    mockChildren = { items: [childFile("f1", "draft.txt")], total_items: 1 };
    mockPatchItem.mockResolvedValue({});
    const user = setupUser();
    render(<LibraryFolderPage folderId={SUB_ID} />);

    await user.click(
      await screen.findByRole("button", { name: "More for draft.txt" })
    );
    await user.click(
      await screen.findByRole("menuitemcheckbox", { name: /Searchable/ })
    );

    expect(mockPatchItem).toHaveBeenCalledWith(
      { kind: "file", id: "f1" },
      { searchable: false }
    );
    await waitFor(() =>
      expect(mockRevalidate).toHaveBeenCalledWith(["f1"], { allFiles: false })
    );
  });

  it("reads the files under a folder again after its Searchable change", async () => {
    mockFolder = SUB;
    mockChildren = {
      items: [{ ...childFile("d1", "Plans"), kind: "folder", file_id: null }],
      total_items: 1,
    };
    mockPatchItem.mockResolvedValue({});
    const user = setupUser();
    render(<LibraryFolderPage folderId={SUB_ID} />);

    await user.click(
      await screen.findByRole("button", { name: "More for Plans" })
    );
    await user.click(
      await screen.findByRole("menuitemcheckbox", { name: /Searchable/ })
    );
    await waitFor(() =>
      expect(mockRevalidate).toHaveBeenCalledWith([], { allFiles: true })
    );
  });

  it("deletes a file from its row menu after a confirmation, with no Undo", async () => {
    mockFolder = SUB;
    mockChildren = {
      items: [childFile("f1", "a.txt")],
      total_items: 1,
    };
    const user = setupUser();
    render(<LibraryFolderPage folderId={SUB_ID} />);

    await user.click(
      await screen.findByRole("button", { name: "More for a.txt" })
    );
    await user.click(await screen.findByRole("menuitem", { name: "Delete" }));
    const dialog = await screen.findByRole("dialog");
    expect(
      within(dialog).getByText(
        "The file and all its versions are deleted for good. You cannot undo this."
      )
    ).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));

    await waitFor(() =>
      expect(mockDeleteItems).toHaveBeenCalledWith([{ kind: "file", id: "f1" }])
    );
    await waitFor(() =>
      expect(mockToastSuccess).toHaveBeenCalledWith("Deleted 1 item")
    );
  });
});

describe("LibraryFolderPage folder delete", () => {
  beforeEach(() => {
    resetLibraryTabsStore();
    selectLibraryTabsUser("user-1");
  });

  it("closes the tabs of the files that the delete took", async () => {
    mockFolder = SUB;
    mockChildren = { items: [CHILD_FOLDER], total_items: 1 };
    mockDeleteItems.mockResolvedValue(["inside-1"]);
    updateLibraryTabs(() =>
      ["inside-1", "kept"].reduce<LibraryTabsState>(
        (state, id) =>
          openFileTab(state, { id, url: `/app/library/files/${id}` }, null),
        EMPTY_LIBRARY_TABS
      )
    );
    const user = setupUser();
    render(<LibraryFolderPage folderId={SUB_ID} />);

    await user.click(
      await screen.findByRole("button", { name: "More for Q4" })
    );
    await user.click(await screen.findByRole("menuitem", { name: "Delete" }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));

    await waitFor(() =>
      expect(mockRevalidate).toHaveBeenCalledWith([], {
        goneFileIds: ["inside-1"],
      })
    );
    expect(getLibraryTabs().tabs.map((tab) => tab.id)).toEqual(["kept"]);
  });
});

describe("LibraryFolderPage Searchable", () => {
  it("names the folder that turns a row off, and offers no switch that does nothing", async () => {
    mockFolder = SUB;
    mockChildren = {
      items: [
        {
          ...childFile("f1", "a.txt"),
          searchable: false,
          searchable_off_by_folder: { id: "plans", name: "Plans" },
        },
      ],
      total_items: 1,
    };
    const user = setupUser();
    render(<LibraryFolderPage folderId={SUB_ID} />);

    await user.click(
      await screen.findByRole("button", { name: "More for a.txt" })
    );
    const toggle = await screen.findByRole("menuitemcheckbox", {
      name: /Searchable/,
    });
    expect(toggle).toHaveTextContent(
      "Off, because the folder Plans is not searchable."
    );
    await user.click(toggle);
    expect(mockPatchItem).not.toHaveBeenCalled();
  });
});

describe("LibraryFolderPage actions in a row", () => {
  it("runs a Searchable change made during a delete after it, not never", async () => {
    mockFolder = SUB;
    mockChildren = {
      items: [childFile("f1", "a.txt"), childFile("f2", "b.txt")],
      total_items: 2,
    };
    let finishDelete: () => void = () => {};
    mockDeleteItems.mockReturnValue(
      new Promise<string[]>((resolve) => {
        finishDelete = () => resolve(["f1"]);
      })
    );
    mockPatchItem.mockResolvedValue({});
    const user = setupUser();
    render(<LibraryFolderPage folderId={SUB_ID} />);

    await user.click(
      await screen.findByRole("button", { name: "More for a.txt" })
    );
    await user.click(await screen.findByRole("menuitem", { name: "Delete" }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(mockDeleteItems).toHaveBeenCalled());

    await user.click(
      await screen.findByRole("button", { name: "More for b.txt" })
    );
    await user.click(
      await screen.findByRole("menuitemcheckbox", { name: /Searchable/ })
    );
    expect(mockPatchItem).not.toHaveBeenCalled();

    finishDelete();
    await waitFor(() =>
      expect(mockPatchItem).toHaveBeenCalledWith(
        { kind: "file", id: "f2" },
        { searchable: false }
      )
    );
  });
});

describe("LibraryFolderPage errors", () => {
  async function expectNotFound() {
    expect(await screen.findByText("Folder not found")).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Back to My files" })
    ).toHaveAttribute("href", "/app/library/my-files");
    expect(
      screen.queryByText("The folder could not be loaded.")
    ).not.toBeInTheDocument();
  }

  it("shows Folder not found for a 404", async () => {
    mockFolderError = new FetchError("missing", 404, null);
    render(<LibraryFolderPage folderId={SUB_ID} />);
    await expectNotFound();
  });

  it("shows Folder not found for a folder of another user (403), as a file does", async () => {
    mockFolderError = new FetchError("forbidden", 403, null);
    render(<LibraryFolderPage folderId={SUB_ID} />);
    await expectNotFound();
  });

  it("shows Folder not found for an id that is not a UUID, with no request", async () => {
    render(<LibraryFolderPage folderId="not-a-uuid" />);
    await expectNotFound();
    expect(mockFolderIds.every((id) => id === null)).toBe(true);
  });

  it("keeps the generic error, with Try again, for a server failure", async () => {
    mockFolderError = new FetchError("failed", 500, null);
    const user = setupUser();
    render(<LibraryFolderPage folderId={SUB_ID} />);
    expect(
      await screen.findByText("The folder could not be loaded.")
    ).toBeInTheDocument();
    expect(screen.queryByText("Folder not found")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(mockFolderRefresh).toHaveBeenCalledTimes(1);
    expect(mockDrivesRefresh).not.toHaveBeenCalled();
  });

  it("keeps the generic error, with Try again, when the drives call fails", async () => {
    mockDrivesError = new FetchError("failed", 500, null);
    const user = setupUser();
    render(<LibraryFolderPage folderId={null} />);
    expect(
      await screen.findByText("The folder could not be loaded.")
    ).toBeInTheDocument();
    expect(screen.queryByText("Folder not found")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(mockDrivesRefresh).toHaveBeenCalledTimes(1);
  });
});

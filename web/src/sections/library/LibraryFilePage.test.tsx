import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { LIVE_FILE, LIVE_FILE_ID } from "@/lib/library/live/testUtils";
import LibraryFilePage from "@/sections/library/LibraryFilePage";
import { FetchError } from "@/lib/fetcher";
import type { LibraryFileView, LibraryVersionView } from "@/lib/library/types";

let mockSearch = "";
const mockGo = jest.fn();
jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  useNavigation: () => ({
    go: mockGo,
    linkTo: (href: string) => ({ href, onClick: jest.fn() }),
  }),
  useSearchParams: () => new URLSearchParams(mockSearch),
}));

jest.mock("@/lib/navigation/hooks", () => ({
  useAppPosition: () => ({
    linkToChat: (id: string, artifactId?: string) => ({
      href: `/app?chatId=${id}${artifactId ? `&artifactId=${artifactId}` : ""}`,
      onClick: jest.fn(),
    }),
    linkToNewSession: (userPrompt?: string, artifactId?: string) => ({
      href: `/app?${new URLSearchParams({
        "user-prompt": userPrompt ?? "",
        ...(artifactId && { artifactId }),
      }).toString()}`,
      onClick: jest.fn(),
    }),
  }),
}));

const mockDeleteItems = jest.fn();
const mockRevalidate = jest.fn();
const mockRecordView = jest.fn();
const mockRestoreVersion = jest.fn();
const mockPatchItem = jest.fn();
jest.mock("@/lib/library/api", () => ({
  patchItem: (...args: unknown[]) => mockPatchItem(...args),
  restoreVersion: (...args: unknown[]) => mockRestoreVersion(...args),
  recordLibraryView: (...args: unknown[]) => mockRecordView(...args),
  deleteLibraryItems: (...args: unknown[]) => mockDeleteItems(...args),
  revalidateLibrary: (...args: unknown[]) => mockRevalidate(...args),
}));

const mockDownloadFile = jest.fn();
// LibraryFilePage.live.test.tsx covers new versions that arrive.
jest.mock("@/lib/library/live/hooks", () => ({
  useLibraryLiveFile: () => ({ event: null, dismiss: () => {} }),
}));

let mockIsMobile = false;
jest.mock("@/hooks/useScreenSize", () => ({
  __esModule: true,
  default: () => ({ isMobile: mockIsMobile }),
}));

jest.mock("@/lib/download", () => ({
  downloadFile: (...args: unknown[]) => mockDownloadFile(...args),
}));

const mockPreviewIds: string[] = [];
jest.mock("@/lib/filePreview/hooks", () => ({
  useChatFilePreview: (fileId: string) => {
    mockPreviewIds.push(fileId);
    return {
      data: undefined,
      error: undefined,
      isLoading: true,
      url: `/api/chat/file/${fileId}`,
      retry: jest.fn(),
    };
  },
}));

const FILE_ID = LIVE_FILE_ID;
const FILE: LibraryFileView = {
  ...LIVE_FILE,
  name: "Q1 plan.pdf",
  folder_id: "folder-1",
  size: 2048,
  mime_type: "application/pdf",
  breadcrumb: [
    { id: "root-1", name: "My files" },
    { id: "folder-1", name: "Planning" },
  ],
  origin_chat_id: "chat-1",
  origin_chat_owned: true,
};
const VERSION_1: LibraryVersionView = {
  version: 1,
  file_id: "blob-1",
  size: 1024,
  title: null,
  reason: null,
  created_at: "2026-10-01T12:00:00Z",
  created_by: null,
  made_by_onyx: true,
  restored_from_version: null,
  on_behalf_of: null,
};

let mockFile: LibraryFileView | undefined;
let mockFileError: Error | undefined;
const mockFileRefresh = jest.fn();
let mockVersionsError: Error | undefined;
const mockVersionCalls: (string | null)[] = [];
jest.mock("@/lib/library/hooks", () => ({
  ...jest.requireActual<typeof import("@/lib/library/hooks")>(
    "@/lib/library/hooks"
  ),
  useLibraryDrives: () => ({
    root: { id: "root-1" },
    isLoading: false,
    error: undefined,
  }),
  useLibraryFile: () => ({
    data: mockFile,
    isLoading: false,
    error: mockFileError,
    refresh: mockFileRefresh,
  }),
  useLibraryViewer: () => ({
    id: "u1",
    email: "owner@example.com",
    name: null,
  }),
  useLibraryVersions: (id: string | null) => {
    mockVersionCalls.push(id);
    return {
      data: id && !mockVersionsError ? [VERSION_1] : undefined,
      isLoading: false,
      error: id ? mockVersionsError : undefined,
      refresh: jest.fn(),
    };
  },
}));

beforeEach(() => {
  mockSearch = "";
  mockIsMobile = false;
  mockGo.mockReset();
  mockRestoreVersion.mockReset();
  mockPatchItem.mockReset().mockResolvedValue({});
  mockDeleteItems.mockReset().mockResolvedValue([]);
  mockRevalidate.mockReset().mockResolvedValue([]);
  mockRecordView.mockReset().mockResolvedValue(undefined);
  mockFile = FILE;
  mockFileError = undefined;
  mockFileRefresh.mockReset().mockResolvedValue(undefined);
  mockVersionsError = undefined;
  mockPreviewIds.length = 0;
  mockVersionCalls.length = 0;
  mockDownloadFile.mockReset();
});

/** Opens the drawer on Details from the "…" menu. */
async function openDetails(user: ReturnType<typeof setupUser>) {
  await user.click(screen.getByRole("button", { name: "More actions" }));
  await user.click(await screen.findByRole("menuitem", { name: "Details" }));
  return screen.findByTestId("library-file-details");
}

describe("LibraryFilePage", () => {
  it("shows the newest version, the actions and the Details", async () => {
    const user = setupUser();
    render(<LibraryFilePage fileId={FILE_ID} />);

    expect(mockPreviewIds.at(-1)).toBe("blob-3");
    expect(screen.queryByTestId("library-file-details")).toBeNull();
    expect(screen.getByTestId("library-version-chip")).toHaveTextContent("v3");
    expect(screen.queryByRole("button", { name: "Share" })).toBeNull();
    const ask = screen.getByRole("link", { name: "Ask Onyx" });
    const askUrl = new URL(ask.getAttribute("href") ?? "", "http://localhost");
    // The file's own chat opens again, with the file in its panel.
    expect(askUrl.pathname).toBe("/app");
    expect(Object.fromEntries(askUrl.searchParams)).toEqual({
      chatId: "chat-1",
      artifactId: FILE_ID,
    });

    await user.click(screen.getByRole("button", { name: "More actions" }));
    await user.click(await screen.findByRole("menuitem", { name: "Download" }));
    expect(mockDownloadFile).toHaveBeenCalledWith("Q1 plan.pdf", {
      url: "/api/chat/file/blob-3",
    });

    const details = await openDetails(user);
    expect(details).toHaveTextContent("My files › Planning");
    expect(details).toHaveTextContent("v3");
    expect(
      screen.getByRole("link", { name: "Open the chat that made it" })
    ).toHaveAttribute("href", "/app?chatId=chat-1");
  });

  it("keeps the header to the version, Ask Onyx and the menu", () => {
    render(<LibraryFilePage fileId={FILE_ID} />);

    const header = screen.getByTestId("library-file-header");
    const crumbs = screen.getByTestId("library-breadcrumb");
    const actions = within(header)
      .getAllByRole("button")
      .filter((el) => !crumbs.contains(el))
      .map((el) => el.getAttribute("aria-label") ?? el.textContent);
    expect(actions).toEqual(["v3", "More actions"]);
    expect(within(header).getAllByRole("link")).toEqual([
      screen.getByRole("link", { name: "Ask Onyx" }),
    ]);
    expect(within(header).queryByRole("img")).toBeNull();
  });

  it("records one view per open of a live file", () => {
    const { rerender } = render(<LibraryFilePage fileId={FILE_ID} />);
    rerender(<LibraryFilePage fileId={FILE_ID} />);

    expect(mockRecordView.mock.calls).toEqual([[FILE_ID]]);
  });

  it("shows an older version from ?version=N", async () => {
    mockSearch = "version=1";
    const user = setupUser();
    render(<LibraryFilePage fileId={FILE_ID} />);

    expect(mockVersionCalls).toContain(FILE_ID);
    expect(mockPreviewIds.at(-1)).toBe("blob-1");
    expect(screen.getByTestId("library-version-chip")).toHaveTextContent(
      "v1 of 3"
    );
    await user.click(screen.getByRole("button", { name: "More actions" }));
    await user.click(await screen.findByRole("menuitem", { name: "Download" }));
    expect(mockDownloadFile).toHaveBeenCalledWith("Q1 plan.pdf", {
      url: "/api/chat/file/blob-1",
    });
    const details = await openDetails(user);
    expect(details).toHaveTextContent("v1");
    expect(details).toHaveTextContent("1 kB");
  });

  it("says above an older version which one shows, and restores it", async () => {
    mockSearch = "version=1";
    mockRestoreVersion.mockResolvedValue({ ...FILE, newest_version: 4 });
    const user = setupUser();
    render(<LibraryFilePage fileId={FILE_ID} />);

    const bar = screen.getByTestId("library-older-version");
    expect(bar).toHaveTextContent("You are viewing version 1 of 3");
    expect(
      within(bar).getByRole("link", { name: "Open newest" })
    ).toHaveAttribute("href", `/app/library/files/${FILE_ID}`);
    await user.click(
      within(bar).getByRole("button", { name: "Restore this version" })
    );

    await waitFor(() =>
      expect(mockRestoreVersion).toHaveBeenCalledWith(FILE_ID, 1, 3)
    );
    await waitFor(() =>
      expect(mockGo).toHaveBeenCalledWith(`/app/library/files/${FILE_ID}`)
    );
  });

  it("shares a stale restore between the bar and the Versions tab", async () => {
    mockSearch = "version=1&tab=versions";
    mockRestoreVersion.mockRejectedValue(
      new FetchError("Conflict", 409, { current_version: 4 })
    );
    const user = setupUser();
    render(<LibraryFilePage fileId={FILE_ID} />);

    const bar = screen.getByTestId("library-older-version");
    await user.click(
      within(bar).getByRole("button", { name: "Restore this version" })
    );

    const panel = screen.getByTestId("library-file-panel");
    expect(
      await within(panel).findByText("Changed since you opened it")
    ).toBeVisible();
    expect(
      within(panel).getByRole("button", { name: "Restore version 1" })
    ).toBeDisabled();
  });

  it("shows no older-version bar on the newest version", () => {
    render(<LibraryFilePage fileId={FILE_ID} />);
    expect(screen.getByTestId("library-version-chip")).toHaveTextContent("v3");
    expect(screen.queryByTestId("library-older-version")).toBeNull();
  });

  it("says when the version does not exist, with no Download", async () => {
    mockSearch = "version=2";
    const user = setupUser();
    render(<LibraryFilePage fileId={FILE_ID} />);

    expect(mockPreviewIds).toHaveLength(0);
    expect(
      screen.getByRole("link", { name: "Open the newest version" })
    ).toBeInTheDocument();
    // Details says so too, not the newest version's data.
    const details = await openDetails(user);
    expect(details).toHaveTextContent("Version not found");
    expect(details).not.toHaveTextContent("v3");
    await user.click(screen.getByRole("button", { name: "More actions" }));
    expect(
      await screen.findByRole("menuitem", { name: "Details" })
    ).toBeVisible();
    expect(screen.queryByRole("menuitem", { name: "Download" })).toBeNull();
  });

  it("treats a ?version that is not a number as not found", async () => {
    mockSearch = "version=latest";
    const user = setupUser();
    render(<LibraryFilePage fileId={FILE_ID} />);

    expect(mockPreviewIds).toHaveLength(0);
    expect(
      screen.getByRole("link", { name: "Open the newest version" })
    ).toBeInTheDocument();
    expect(await openDetails(user)).toHaveTextContent("Version not found");
  });

  it("opens on the Versions tab from ?tab=versions", () => {
    mockSearch = "tab=versions";
    render(<LibraryFilePage fileId={FILE_ID} />);

    expect(screen.getByRole("tab", { name: "Versions" })).toHaveAttribute(
      "aria-selected",
      "true"
    );
  });

  it("opens the Versions drawer from the version chip, and closes it", async () => {
    const user = setupUser();
    render(<LibraryFilePage fileId={FILE_ID} />);

    await user.click(screen.getByTestId("library-version-chip"));
    expect(screen.getByRole("tab", { name: "Versions" })).toHaveAttribute(
      "aria-selected",
      "true"
    );
    await user.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByTestId("library-file-panel")).toBeNull();
  });

  it("closes the drawer on Escape and gives focus back to the chip", async () => {
    const user = setupUser();
    render(<LibraryFilePage fileId={FILE_ID} />);

    const chip = screen.getByTestId("library-version-chip");
    await user.click(chip);
    await user.click(screen.getByRole("tab", { name: "Details" }));
    await user.keyboard("{Escape}");
    expect(screen.queryByTestId("library-file-panel")).toBeNull();
    expect(chip).toHaveFocus();
  });

  it("makes the page under a full-screen drawer inert", async () => {
    mockIsMobile = true;
    const user = setupUser();
    render(<LibraryFilePage fileId={FILE_ID} />);

    const header = screen.getByTestId("library-file-header");
    expect(header.closest("[inert]")).toBeNull();
    await user.click(screen.getByTestId("library-version-chip"));
    expect(header.closest("[inert]")).not.toBeNull();
    const panel = screen.getByTestId("library-file-panel");
    expect(panel.closest("[inert]")).toBeNull();
    await user.click(within(panel).getByRole("button", { name: "Close" }));
    expect(header.closest("[inert]")).toBeNull();
  });

  it("offers a retry when the versions fail to load", () => {
    mockSearch = "version=1";
    mockVersionsError = new FetchError("Server error", 500, null);
    render(<LibraryFilePage fileId={FILE_ID} />);

    expect(
      screen.getByText("The version could not be loaded.")
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeVisible();
    expect(screen.queryByText("Version not found")).toBeNull();
  });

  it("shows the unavailable page for a missing file", () => {
    mockFile = undefined;
    mockFileError = new FetchError("File not found", 404, null);
    render(<LibraryFilePage fileId={FILE_ID} />);

    expect(screen.getByText("This file is not available")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open My files" })).toHaveAttribute(
      "href",
      "/app/library/my-files"
    );
    expect(screen.queryByTestId("library-file-header")).toBeNull();
  });

  it("shows an error with Try again for a failed load", async () => {
    mockFile = undefined;
    mockFileError = new FetchError("Server error", 500, null);
    const user = setupUser();
    render(<LibraryFilePage fileId={FILE_ID} />);

    expect(
      screen.getByText("The file could not be loaded.")
    ).toBeInTheDocument();
    expect(screen.queryByText("This file is not available")).toBeNull();

    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(mockFileRefresh).toHaveBeenCalledTimes(1);
  });
});

describe("Searchable on the file page", () => {
  it("names the folder that turns the file off, and offers no switch that does nothing", async () => {
    mockFile = {
      ...FILE,
      // The file's own flag is on; the folder above turns it off.
      searchable: true,
      searchable_off_by_folder: { id: "folder-1", name: "Planning" },
    };
    const user = setupUser();
    render(<LibraryFilePage fileId={FILE_ID} />);

    await user.click(screen.getByRole("button", { name: "More actions" }));
    const toggle = await screen.findByRole("menuitemcheckbox", {
      name: /Searchable/,
    });
    expect(toggle).toHaveTextContent(
      "Off, because the folder Planning is not searchable."
    );
    expect(toggle).toHaveAttribute("aria-checked", "false");
    await user.click(toggle);
    expect(mockPatchItem).not.toHaveBeenCalled();
    await user.click(await screen.findByRole("menuitem", { name: "Details" }));
    expect(await screen.findByTestId("library-file-details")).toHaveTextContent(
      "No: the folder Planning is not searchable"
    );
  });
});

describe("Delete on the file page", () => {
  it("asks to confirm, deletes the file and goes to its folder", async () => {
    mockFile = FILE;
    const user = setupUser();
    render(<LibraryFilePage fileId={FILE_ID} />);

    await user.click(screen.getByRole("button", { name: "More actions" }));
    await user.click(await screen.findByRole("menuitem", { name: "Delete" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Delete Q1 plan.pdf?")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));

    await waitFor(() =>
      expect(mockDeleteItems).toHaveBeenCalledWith([
        { kind: "file", id: FILE_ID },
      ])
    );
    await waitFor(() =>
      expect(mockGo).toHaveBeenCalledWith("/app/library/folders/folder-1")
    );
  });
});

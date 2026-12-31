import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import LibraryListPage from "@/sections/library/LibraryListPage";
import type {
  LibraryChild,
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

let mockIsMobile = false;
jest.mock("@/hooks/useScreenSize", () => ({
  __esModule: true,
  default: () => ({ isMobile: mockIsMobile }),
}));

const mockRevalidate = jest.fn();
const mockDeleteItems = jest.fn();
jest.mock("@/lib/library/api", () => ({
  revalidateLibrary: (...args: unknown[]) => mockRevalidate(...args),
  deleteLibraryItems: (...args: unknown[]) => mockDeleteItems(...args),
  patchItem: jest.fn(),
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

jest.mock("@/sections/library/LibraryNewMenu", () => ({
  __esModule: true,
  default: () => <div data-testid="library-new-menu" />,
  LibraryNewDropdown: () => <div data-testid="library-new-placeholder" />,
}));

jest.mock("@/sections/library/MoveDialog", () => ({
  __esModule: true,
  default: ({ sourceFolderId }: { sourceFolderId: string }) => (
    <div data-testid="move-dialog-source">{sourceFolderId}</div>
  ),
}));

let mockRecentCalls = 0;
let mockCurrentView = "all";
// undefined: the first read is still in flight.
let mockList: PaginatedReturnLibraryChild | undefined = {
  items: [],
  total_items: 0,
};
let mockRoot: { id: string } | undefined;
let mockSuggested: LibraryChild[] | undefined = [];
// The search terms the page asked for, and the results it gets.
const mockSearchTerms: string[] = [];
let mockSearch: PaginatedReturnLibraryChild = { items: [], total_items: 0 };
// The term whose rows `mockSearch` holds; another term still loads.
let mockSearchLoadedTerm: string | null = null;
jest.mock("@/lib/library/hooks", () => ({
  useLibraryNameSearch: jest.requireActual<
    typeof import("@/lib/library/hooks")
  >("@/lib/library/hooks").useLibraryNameSearch,
  useCurrentLibraryView: () => mockCurrentView,
  useLibraryDrives: () => ({ root: mockRoot, isLoading: false }),
  useLibrarySuggested: () => ({
    data: mockSuggested,
    isLoading: mockSuggested === undefined,
    error: undefined,
  }),
  useLibrarySearch: (q: string) => {
    const term = q.trim();
    if (term) mockSearchTerms.push(term);
    const previous =
      mockSearchLoadedTerm !== null && term !== mockSearchLoadedTerm;
    return {
      data: term && !previous ? mockSearch : undefined,
      isLoading: previous,
      error: undefined,
    };
  },
  useLibraryRecent: () => {
    mockRecentCalls += 1;
    return {
      data: mockList,
      isLoading: mockList === undefined,
      error: undefined,
    };
  },
}));

function file(id: string, name: string) {
  const row: LibraryChild = {
    kind: "file",
    id,
    name,
    updated_at: "2026-11-01T12:00:00Z",
    size: 10,
    mime_type: "text/plain",
    file_id: `stored-${id}`,
    searchable: true,
    location: [],
    thumbnail_file_id: null,
    newest_version: null,
    newest_made_by_onyx: false,
    newest_author: null,
  };
  return row;
}

beforeEach(() => {
  mockGo.mockReset();
  mockRevalidate.mockReset().mockResolvedValue([]);
  mockDeleteItems.mockReset().mockResolvedValue([]);
  mockToastSuccess.mockReset();
  mockToastError.mockReset();
  mockRecentCalls = 0;
  mockList = { items: [], total_items: 0 };
  mockRoot = undefined;
  mockSuggested = [];
  mockSearchTerms.length = 0;
  mockSearch = { items: [], total_items: 0 };
  mockSearchLoadedTerm = null;
  mockIsMobile = false;
  mockCurrentView = "all";
});

describe("LibraryListPage", () => {
  it("shows the All empty state", async () => {
    render(<LibraryListPage />);
    expect(
      await screen.findByText("Files you open, upload or change show here.")
    ).toBeInTheDocument();
    expect(screen.getByText("No recent files")).toBeInTheDocument();
    expect(screen.queryByText("No files yet")).toBeNull();
    expect(mockRecentCalls).toBeGreaterThan(0);
  });

  it("puts a Recent heading over the home table", async () => {
    mockSuggested = [file("s1", "deck.pptx")];
    mockList = { items: [file("f1", "recent.txt")], total_items: 1 };
    render(<LibraryListPage />);

    expect(
      await screen.findByRole("heading", { level: 2, name: "Recent" })
    ).toBeInTheDocument();
    expect(screen.getByRole("table", { name: "Recent" })).toBeInTheDocument();
  });

  it("holds the title, the search and New in one header", async () => {
    mockRoot = { id: "root-1" };
    render(<LibraryListPage />);

    const header = await screen.findByTestId("library-page-header");
    expect(
      within(header).getByRole("heading", { level: 1, name: "Home" })
    ).toBeInTheDocument();
    expect(within(header).getByTestId("library-new-menu")).toBeInTheDocument();
    expect(
      within(header).getByTestId("library-home-search")
    ).toBeInTheDocument();
  });

  it("shows the view switch on a phone", async () => {
    mockIsMobile = true;
    mockCurrentView = "myFiles";
    const user = setupUser();
    render(<LibraryListPage />);

    const views = await screen.findByTestId("library-view-switch");
    expect(
      within(views).getByRole("tab", { name: "My files", selected: true })
    ).toBeInTheDocument();
    expect(
      within(views).queryByRole("tab", { name: "Shared with me" })
    ).toBeNull();
    await user.click(within(views).getByRole("tab", { name: "Home" }));
    expect(mockGo).toHaveBeenCalledWith("/app/library");
  });

  it("shows no view switch on a wide screen", async () => {
    render(<LibraryListPage />);
    await screen.findByText("No recent files");
    expect(screen.queryByTestId("library-view-switch")).toBeNull();
  });

  it("shows Recent as loading, not empty, until the first page arrives", async () => {
    mockList = undefined;
    const { rerender } = render(<LibraryListPage />);

    expect(await screen.findByRole("status")).toBeInTheDocument();
    expect(screen.queryByText(/show here/)).toBeNull();

    mockList = { items: [], total_items: 0 };
    rerender(<LibraryListPage />);
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("names a row's folder and who changed it", async () => {
    mockRoot = { id: "root-1" };
    const myFiles = { id: "root-1", name: "My files" };
    mockList = {
      items: [
        {
          ...file("f1", "plan.txt"),
          location: [myFiles, { id: "plans", name: "Plans" }],
          newest_version: 2,
          newest_made_by_onyx: true,
        },
        { ...file("f2", "top.txt"), location: [myFiles] },
      ],
      total_items: 2,
    };
    render(<LibraryListPage />);

    const inFolder = await screen.findByRole("row", { name: "Open plan.txt" });
    expect(within(inFolder).getByText("Plans")).toBeInTheDocument();
    expect(within(inFolder).getByText(/ by Onyx$/)).toBeInTheDocument();
    const atTop = screen.getByRole("row", { name: "Open top.txt" });
    expect(within(atTop).queryByText("My files")).toBeNull();
    expect(within(atTop).queryByText(/ by /)).toBeNull();
  });

  it("asks to confirm, then deletes a row for good", async () => {
    mockList = { items: [file("f1", "old.txt")], total_items: 1 };
    const user = setupUser();
    const { rerender } = render(<LibraryListPage />);

    await user.click(screen.getByRole("button", { name: "More for old.txt" }));
    await user.click(await screen.findByRole("menuitem", { name: "Delete" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Delete old.txt?")).toBeInTheDocument();
    expect(mockDeleteItems).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));

    await waitFor(() =>
      expect(mockDeleteItems).toHaveBeenCalledWith([{ kind: "file", id: "f1" }])
    );
    await waitFor(() => expect(mockRevalidate).toHaveBeenCalled());
    expect(mockToastSuccess).toHaveBeenCalledWith("Deleted 1 item");
    // The refreshed list no longer has the row.
    mockList = { items: [], total_items: 0 };
    rerender(<LibraryListPage />);
    expect(screen.queryByText("old.txt")).toBeNull();
  });

  it("opens Move for a Recent row at its folder", async () => {
    mockList = {
      items: [
        {
          ...file("f1", "plan.txt"),
          location: [
            { id: "root-1", name: "My files" },
            { id: "plans", name: "Plans" },
          ],
        },
      ],
      total_items: 1,
    };
    const user = setupUser();
    render(<LibraryListPage />);

    await user.click(
      await screen.findByRole("button", { name: "More for plan.txt" })
    );
    await user.click(await screen.findByRole("menuitem", { name: "Move" }));

    expect(await screen.findByTestId("move-dialog-source")).toHaveTextContent(
      "plans"
    );
  });

  // Home
  describe("home", () => {
    function inFolder(
      row: LibraryChild,
      location: LibraryChild["location"],
      changes: Partial<LibraryChild>
    ): LibraryChild {
      return { ...row, location, ...changes };
    }

    it("names what changed each suggested file and where", async () => {
      mockRoot = { id: "root-1" };
      const myFiles = { id: "root-1", name: "My files" };
      const plans = { id: "plans", name: "Q1 Planning" };
      mockSuggested = [
        inFolder(file("s1", "deck.pptx"), [myFiles, plans], {
          newest_version: 1,
        }),
        inFolder(file("s2", "capacity.xlsx"), [myFiles, plans], {
          newest_version: 3,
          newest_made_by_onyx: true,
        }),
        inFolder(file("s3", "notes.md"), [], {
          newest_version: 2,
          newest_author: {
            id: "u3",
            email: "sam@example.com",
            name: "Sam Lee",
          },
        }),
      ];
      const user = setupUser();
      render(<LibraryListPage />);

      const cards = await screen.findAllByTestId("library-suggested-card");
      expect(cards).toHaveLength(3);
      expect(cards[0]).toHaveTextContent("New in Q1 Planning");
      expect(cards[1]).toHaveTextContent("Updated by Onyx in Q1 Planning");
      expect(cards[2]).toHaveTextContent("Updated by Sam Lee in My files");
      expect(cards[2]).toHaveAccessibleDescription(
        "Updated by Sam Lee in My files"
      );
      await user.click(cards[1]!);
      expect(mockGo).toHaveBeenCalledWith("/app/library/files/s2");
    });

    it("hides Suggested when it is empty", async () => {
      mockList = { items: [file("f1", "plan.txt")], total_items: 1 };
      render(<LibraryListPage />);

      expect(await screen.findByLabelText("Open plan.txt")).toBeInTheDocument();
      expect(screen.queryByTestId("library-suggested")).toBeNull();
    });

    it("swaps the table for search results and back", async () => {
      mockSuggested = [file("s1", "deck.pptx")];
      mockList = { items: [file("f1", "recent.txt")], total_items: 1 };
      mockSearch = { items: [file("f2", "match.txt")], total_items: 1 };
      const user = setupUser();
      render(<LibraryListPage />);

      expect(
        await screen.findByLabelText("Open recent.txt")
      ).toBeInTheDocument();
      const search = screen.getByRole("searchbox", {
        name: "Search names in Library",
      });
      await user.type(search, "match");

      expect(
        await screen.findByTestId("library-results-heading")
      ).toHaveTextContent("Results for “match”");
      expect(
        screen.getByRole("heading", { level: 1, name: "Search results" })
      ).toBeInTheDocument();
      expect(
        await screen.findByLabelText("Open match.txt")
      ).toBeInTheDocument();
      expect(screen.queryByLabelText("Open recent.txt")).toBeNull();
      expect(screen.queryByTestId("library-suggested")).toBeNull();
      expect(mockSearchTerms).toContain("match");

      await user.keyboard("{Escape}");
      expect(
        await screen.findByLabelText("Open recent.txt")
      ).toBeInTheDocument();
      expect(screen.queryByTestId("library-results-heading")).toBeNull();
      expect(screen.getByTestId("library-suggested")).toBeInTheDocument();
    });

    it("does not show the previous term's rows while a new term loads", async () => {
      mockSearch = { items: [file("f2", "match.txt")], total_items: 1 };
      mockSearchLoadedTerm = "mat";
      const user = setupUser();
      render(<LibraryListPage />);

      await user.type(
        screen.getByRole("searchbox", { name: "Search names in Library" }),
        "match"
      );

      expect(
        await screen.findByTestId("library-results-heading")
      ).toHaveTextContent("Results for “match”");
      expect(screen.queryByLabelText("Open match.txt")).toBeNull();
      expect(screen.getByRole("status")).toBeInTheDocument();
    });
  });

  describe("search", () => {
    it("says it looks at names and offers a content search in chat", async () => {
      const user = setupUser();
      render(<LibraryListPage />);

      await user.type(
        screen.getByRole("searchbox", { name: "Search names in Library" }),
        "apollo"
      );

      expect(await screen.findByText("No matches")).toBeInTheDocument();
      expect(
        screen.getByText(/Library search looks only at file and folder names/)
      ).toBeInTheDocument();
      expect(
        screen.getByRole("link", { name: "Ask Onyx to search the content" })
      ).toHaveAttribute(
        "href",
        `/app?${new URLSearchParams({
          "user-prompt": "Search the content of my Library files for: apollo",
        })}`
      );
    });
  });
});

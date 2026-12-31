/**
 * The file page with its real data hooks and a mocked server: what a person
 * sees when a version arrives, and that the page asks for nothing new with
 * the co-editing switch off.
 */
import {
  act,
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import {
  ANA,
  feedAnswer,
  feedEntry,
  LIVE_FILE,
  LIVE_FILE_ID,
  mockFetchByPath,
  settingsFallback,
  VIEWER,
} from "@/lib/library/live/testUtils";
import type {
  LibraryFeedEntryView,
  LibraryFileView,
  LibraryVersionView,
} from "@/lib/library/types";
import type { ChatFilePreviewData } from "@/lib/filePreview/loadChatFilePreview";
import { highlightOf } from "@/lib/library/live/highlight";
import { SWR_KEYS } from "@/lib/swr-keys";
import LibraryFilePage from "@/sections/library/LibraryFilePage";
import {
  LibraryTabActionsProvider,
  LibraryTabActionsSlot,
} from "@/sections/library/LibraryTabActions";

let mockSearch = "";
jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  useNavigation: () => ({
    go: jest.fn(),
    linkTo: (href: string) => ({ href, onClick: jest.fn() }),
  }),
  useSearchParams: () => new URLSearchParams(mockSearch),
}));

jest.mock("@/lib/navigation/hooks", () => ({
  useAppPosition: () => ({
    linkToChat: (id: string) => ({ href: `/app?chatId=${id}` }),
    linkToNewSession: () => ({ href: "/app" }),
  }),
}));

jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({
    user: jest.requireActual<typeof import("@/lib/library/live/testUtils")>(
      "@/lib/library/live/testUtils"
    ).VIEWER,
  }),
}));

jest.mock("@/lib/library/live/highlight", () => {
  const actual = jest.requireActual<
    typeof import("@/lib/library/live/highlight")
  >("@/lib/library/live/highlight");
  return { ...actual, highlightOf: jest.fn(actual.highlightOf) };
});

// A test that sets `mockRealPreview` loads previews through `mockPreviews`.
let mockRealPreview = false;
const mockPreviews = new Map<string, Promise<ChatFilePreviewData>>();
jest.mock("@/lib/filePreview/loadChatFilePreview", () => ({
  ...jest.requireActual<typeof import("@/lib/filePreview/loadChatFilePreview")>(
    "@/lib/filePreview/loadChatFilePreview"
  ),
  loadChatFilePreview: (fileId: string) =>
    mockPreviews.get(fileId) ?? Promise.reject(new Error(fileId)),
}));

const mockPreviewIds: string[] = [];
jest.mock("@/lib/filePreview/hooks", () => ({
  prefetchChatFilePreview: jest.fn(),
  useChatFilePreview: (fileId: string, displayName: string) => {
    if (mockRealPreview)
      return jest
        .requireActual<typeof import("@/lib/filePreview/hooks")>(
          "@/lib/filePreview/hooks"
        )
        .useChatFilePreview(fileId, displayName);
    mockPreviewIds.push(fileId);
    return {
      data: {
        kind: "markdown",
        name: "Plan.md",
        mimeType: "text/markdown",
        text: `Text of ${fileId}`,
        size: 10,
      },
      error: undefined,
      isLoading: false,
      url: `/api/chat/file/${fileId}`,
      retry: jest.fn(),
    };
  },
}));

const FILE: LibraryFileView = { ...LIVE_FILE };
const FILE_KEY = SWR_KEYS.libraryFile(LIVE_FILE_ID);
const VIEW_PATH = `${FILE_KEY}/view`;
const VERSIONS_KEY = SWR_KEYS.libraryVersions(LIVE_FILE_ID);
const FEED_AFTER_3 = SWR_KEYS.libraryFeed(LIVE_FILE_ID, 3);
const FEED_AFTER_4 = SWR_KEYS.libraryFeed(LIVE_FILE_ID, 4);
const FEED_AFTER_5 = SWR_KEYS.libraryFeed(LIVE_FILE_ID, 5);

/** The page under the end of the tab strip, which holds its actions. */
function FilePage() {
  return (
    <LibraryTabActionsProvider>
      <LibraryTabActionsSlot />
      <LibraryFilePage fileId={LIVE_FILE_ID} />
    </LibraryTabActionsProvider>
  );
}

function version(
  number: number,
  overrides: Partial<LibraryVersionView> = {}
): LibraryVersionView {
  return {
    version: number,
    file_id: `blob-${number}`,
    size: number * 10,
    title: null,
    reason: null,
    created_at: `2026-11-0${number}T12:00:00Z`,
    created_by: { id: "u1", email: "owner@example.com", name: null },
    made_by_onyx: false,
    on_behalf_of: null,
    restored_from_version: null,
    ...overrides,
  };
}

/** Onyx saved v3 for Ana, so the page names her and not the owner. */
const V3_FOR_ANA = version(3, {
  made_by_onyx: true,
  created_by: null,
  on_behalf_of: ANA,
});

/**
 * A server whose file gets `arriving` as v4 at the first poll, and `next`
 * as v5 at the poll after it. `skipped`: versions before v4 that the
 * first answer leaves out.
 */
function mockServer(
  arriving: LibraryFeedEntryView = feedEntry(4),
  first: LibraryVersionView = version(3),
  next?: LibraryFeedEntryView,
  skipped = 0
): string[] {
  let versions = [first, version(2), version(1)];
  let record = FILE;
  return mockFetchByPath((path) => {
    if (path === FILE_KEY) return { body: record };
    if (path === VIEW_PATH) return { body: null };
    if (path === SWR_KEYS.libraryDrives)
      return { body: [{ id: "root-1", name: "My files" }] };
    if (path === VERSIONS_KEY) return { body: versions };
    if (path === FEED_AFTER_3) {
      versions = [
        version(4, {
          made_by_onyx: arriving.made_by_onyx,
          created_by: arriving.created_by,
          on_behalf_of: arriving.on_behalf_of,
        }),
        ...versions,
      ];
      record = { ...FILE, newest_version: 4, file_id: "blob-4", size: 40 };
      return { body: feedAnswer([arriving], skipped) };
    }
    if (path === FEED_AFTER_4 && next) {
      versions = [version(5), ...versions];
      record = { ...FILE, newest_version: 5, file_id: "blob-5", size: 50 };
      return { body: feedAnswer([next]) };
    }
    if (path === FEED_AFTER_4) return { body: feedAnswer([], 0, 4) };
    if (path === FEED_AFTER_5) return { body: feedAnswer([], 0, 5) };
    return undefined;
  });
}

function renderPage() {
  return render(<FilePage />, {
    swrConfig: { fallback: settingsFallback() },
  });
}

/** Each change mark on the document, as "<kind>: <text>". */
function changeMarks(): string[] {
  return Array.from(
    screen
      .getByTestId("library-document-page")
      .querySelectorAll("[data-library-change]")
  ).map(
    (node) =>
      `${node.getAttribute("data-library-change")}: ${node.textContent ?? ""}`
  );
}

async function findChangeMarks(expected: string[]) {
  await waitFor(() => expect(changeMarks()).toEqual(expected));
}

function liveStatus(): Promise<HTMLElement> {
  // The page loader is a status too, so the test finds the live one by id.
  return screen.findByTestId("library-live-status");
}

/** The calls that record a view (Recent). */
function viewRecords(requested: string[]): string[] {
  return requested.filter((path) => path === VIEW_PATH);
}

beforeEach(() => {
  mockSearch = "";
  mockRealPreview = false;
  mockPreviews.clear();
  jest.mocked(highlightOf).mockClear();
  mockPreviewIds.length = 0;
});

describe("LibraryFilePage, live", () => {
  it("names the user that Onyx saved the version for", async () => {
    mockServer(feedEntry(4), V3_FOR_ANA);
    // Keep the page on v3 so the meta line stays the one of v3.
    mockSearch = "version=3";
    renderPage();

    const page = await screen.findByTestId("library-document-page");
    await waitFor(() =>
      expect(page).toHaveTextContent("Drafted by Onyx for Ana")
    );
    expect(page).not.toHaveTextContent("owner@example.com");
    expect(screen.queryByTestId("library-file-origin-chat")).toBeNull();
  });

  it("links Drafted by Onyx to the chat of the version, when there is one", async () => {
    mockServer(feedEntry(4), { ...V3_FOR_ANA, chat_id: "chat-9" });
    mockSearch = "version=3";
    renderPage();

    const link = await screen.findByRole("link", {
      name: "Drafted by Onyx for Ana",
    });
    expect(link).toHaveAttribute("href", "/app?chatId=chat-9");
  });

  it("offers Restore of the version before the change, and explains the marks", async () => {
    mockServer();
    renderPage();

    const status = await liveStatus();
    await waitFor(() =>
      expect(status).toHaveTextContent("Onyx changed this file for Ana")
    );
    expect(
      await screen.findByRole("button", {
        name: "Restore version 3, the version before this change",
      })
    ).toBeInTheDocument();
    expect(screen.getByTestId("library-live-version")).toHaveTextContent(
      /^v4 · /
    );
    expect(await screen.findByTestId("library-live-legend")).toBeVisible();
  });

  it("shows a version that arrives, with no second read of the file", async () => {
    const requested = mockServer();
    renderPage();

    const status = await liveStatus();
    expect(status).toHaveAttribute("role", "status");
    await waitFor(() =>
      expect(status).toHaveTextContent("Onyx changed this file for Ana")
    );
    expect(status).toHaveTextContent("Purpose of v4");
    // The controls are outside the status region.
    expect(within(status).queryByRole("button")).toBeNull();
    expect(
      screen.getByRole("button", { name: "Show list of changes" })
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByTestId("library-version-chip")).toHaveTextContent("v4")
    );
    expect(mockPreviewIds.at(-1)).toBe("blob-4");
    await waitFor(() =>
      expect(requested.filter((path) => path === VERSIONS_KEY)).toHaveLength(2)
    );
    await waitFor(() => expect(requested).toContain(FEED_AFTER_4));
    // The page load and the read for v4; only the open records a view.
    expect(requested.filter((path) => path === FILE_KEY)).toHaveLength(2);
    expect(viewRecords(requested)).toEqual([VIEW_PATH]);
  });

  it("says that the person saved the version that arrives", async () => {
    mockServer(
      feedEntry(4, {
        made_by_onyx: false,
        on_behalf_of: null,
        created_by: { ...VIEWER, name: null },
        change: null,
      })
    );
    renderPage();

    const status = await liveStatus();
    await waitFor(() =>
      expect(status).toHaveTextContent("You saved a new version")
    );
    expect(
      screen.queryByRole("button", { name: "Show list of changes" })
    ).toBeNull();
  });

  it("puts the focus on the version chip on Dismiss", async () => {
    const user = setupUser();
    mockServer();
    renderPage();

    const status = await liveStatus();
    await waitFor(() =>
      expect(status).toHaveTextContent("Onyx changed this file")
    );
    await user.click(screen.getByRole("button", { name: "Dismiss" }));

    expect(status).toBeEmptyDOMElement();
    expect(screen.getByTestId("library-version-chip")).toHaveFocus();
  });

  it("keeps a person on the version of their link, with only a notice", async () => {
    mockSearch = "version=3";
    const requested = mockServer();
    renderPage();

    const status = await liveStatus();
    await waitFor(() =>
      expect(status).toHaveTextContent("This file has a newer version")
    );
    expect(status).not.toHaveTextContent("Onyx changed this file");
    await waitFor(() =>
      expect(screen.getByTestId("library-version-chip")).toHaveTextContent(
        "v3 of 4"
      )
    );
    expect(mockPreviewIds.at(-1)).toBe("blob-3");
    expect(
      screen.getByRole("link", { name: "Open the newest version" })
    ).toBeVisible();
    // The page shows an older version now, so the feed stops.
    expect(requested).not.toContain(FEED_AFTER_4);
  });

  it("asks for no feed on an older version", async () => {
    mockSearch = "version=2";
    const requested = mockServer();
    renderPage();

    expect(await screen.findByTestId("library-version-chip")).toHaveTextContent(
      "v2 of 3"
    );
    await waitFor(() => expect(mockPreviewIds.at(-1)).toBe("blob-2"));
    expect(requested.filter((path) => path.includes("/feed"))).toEqual([]);
    expect(screen.getByTestId("library-live-status")).toBeEmptyDOMElement();
  });

  describe("change marks", () => {
    it("marks the changes of the version that arrives", async () => {
      mockServer();
      renderPage();
      await findChangeMarks(["changed: Text of blob-4"]);
      // The live region holds only the notice.
      expect(
        within(await liveStatus()).queryByText("Text of blob-4")
      ).toBeNull();
    });

    it("marks nothing when more than one version arrived", async () => {
      mockServer(feedEntry(4), version(3), undefined, 1);
      renderPage();
      const status = await liveStatus();
      await waitFor(() =>
        expect(status).toHaveTextContent("2 new versions arrived")
      );
      expect(screen.getByText("Text of blob-4")).toBeVisible();
      expect(changeMarks()).toEqual([]);
    });

    it("clears the marks on Dismiss", async () => {
      const user = setupUser();
      mockServer();
      renderPage();
      await findChangeMarks(["changed: Text of blob-4"]);

      await user.click(screen.getByRole("button", { name: "Dismiss" }));
      expect(changeMarks()).toEqual([]);
    });

    it("shows only the changes of the next event", async () => {
      mockServer(
        feedEntry(4),
        version(3),
        feedEntry(5, {
          change: {
            status: "SAVED",
            base_version: 4,
            merged_over_version: null,
            format_name: "markdown",
            purpose: null,
            changes: [
              {
                kind: "removed",
                key: "lines:2+1",
                anchor: "lines:2+0",
                label: null,
                before: "gone",
                after: null,
              },
            ],
            changes_total: 1,
          },
        })
      );
      renderPage();
      await findChangeMarks(["removed: Text was removed here"]);
      expect(screen.getByText("Text of blob-5")).toBeVisible();
    });

    it("clears the marks on an explicit switch of version", async () => {
      mockServer();
      const { rerender } = renderPage();
      await findChangeMarks(["changed: Text of blob-4"]);

      mockSearch = "version=4";
      rerender(<FilePage />);
      await waitFor(() =>
        expect(screen.getByTestId("library-version-chip")).toHaveTextContent(
          "v4"
        )
      );
      expect(screen.getByText("Text of blob-4")).toBeVisible();
      expect(changeMarks()).toEqual([]);
    });
  });
});

function markdown(text: string): ChatFilePreviewData {
  return {
    kind: "markdown",
    name: "Plan.md",
    mimeType: "text/markdown",
    text,
    size: text.length,
  };
}

// Only a version that arrives live keeps the view.
describe("LibraryFilePage, a version chosen in the drawer", () => {
  it("shows the loader, then the version from the top", async () => {
    mockRealPreview = true;
    mockPreviews.set("blob-3", Promise.resolve(markdown("Text of v3")));
    mockFetchByPath((path) => {
      if (path === FILE_KEY) return { body: FILE };
      if (path === VIEW_PATH) return { body: null };
      if (path === SWR_KEYS.libraryDrives) return { body: [{ id: "root-1" }] };
      if (path === VERSIONS_KEY)
        return { body: [version(3), version(2), version(1)] };
      if (path === FEED_AFTER_3) return { body: feedAnswer([], 0, 3) };
      return undefined;
    });
    const { rerender } = renderPage();
    expect(await screen.findByText("Text of v3")).toBeVisible();
    const canvas = screen.getByTestId("library-scroll-canvas");
    canvas.scrollTop = 240;
    canvas.dispatchEvent(new Event("scroll"));

    let finish: (data: ChatFilePreviewData) => void = () => {};
    mockPreviews.set(
      "blob-2",
      new Promise((resolve) => {
        finish = resolve;
      })
    );
    // The drawer's Open link moves to `?version=2`.
    mockSearch = "version=2";
    rerender(<FilePage />);

    await waitFor(() =>
      expect(screen.getByTestId("library-version-chip")).toHaveTextContent(
        "v2 of 3"
      )
    );
    expect(screen.queryByText("Text of v3")).toBeNull();
    expect(screen.queryByTestId("library-scroll-canvas")).toBeNull();

    await act(async () => finish(markdown("Text of v2")));
    expect(await screen.findByText("Text of v2")).toBeVisible();
    const next = screen.getByTestId("library-scroll-canvas");
    expect(next).not.toBe(canvas);
    expect(next.scrollTop).toBe(0);
  });
});

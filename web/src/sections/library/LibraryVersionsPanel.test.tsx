import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import userEvent from "@testing-library/user-event";
import { type ComponentProps } from "react";
import LibraryVersionsPanel from "@/sections/library/LibraryVersionsPanel";
import { FetchError } from "@/lib/fetcher";
import { newestKnownVersion } from "@/lib/library/constants";
import { useRestoreLibraryVersion } from "@/lib/library/hooks";
import type { LibraryFileView, LibraryVersionView } from "@/lib/library/types";

const mockGo = jest.fn();
jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  useNavigation: () => ({
    go: mockGo,
    linkTo: (href: string) => ({ href, onClick: jest.fn() }),
  }),
}));

jest.mock("@/lib/navigation/hooks", () => ({
  useAppPosition: () => ({
    linkToChat: (id: string) => ({ href: `/app?chatId=${id}` }),
  }),
}));

const VIEWER = { id: "viewer-1", email: "me@example.com", name: "Me" };
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ user: { id: "viewer-1", email: "me@example.com" } }),
}));

// Each stored file's text is "line one" and then its id, or `mockTextOf`.
let mockTextOf: ((fileId: string) => string) | null = null;
jest.mock("@/lib/filePreview/hooks", () => ({
  useChatFilePreview: (fileId: string) => ({
    data: {
      kind: "markdown",
      name: "plan.md",
      mimeType: "text/markdown",
      text: mockTextOf?.(fileId) ?? `line one\n${fileId}\n`,
      size: 20,
    },
    error: undefined,
    isLoading: false,
    url: `/api/chat/file/${fileId}`,
    retry: jest.fn(),
  }),
}));

const mockRestoreVersion = jest.fn();
const mockRevalidate = jest.fn();
jest.mock("@/lib/library/api", () => ({
  restoreVersion: (...args: unknown[]) => mockRestoreVersion(...args),
  revalidateLibrary: (...args: unknown[]) => mockRevalidate(...args),
}));

const FILE_ID = "0b8f1c2e-5d4a-4c1b-9a7e-3f2d1c0b9a8e";
const PERSON = { id: "u1", email: "owner@example.com", name: null };
const FILE: LibraryFileView = {
  id: FILE_ID,
  name: "Q1 plan.pdf",
  folder_id: "folder-1",
  newest_version: 2,
  file_id: "blob-2",
  size: 2048,
  mime_type: "application/pdf",
  updated_at: "2026-11-01T12:00:00Z",
  searchable: true,
  breadcrumb: [{ id: "root-1", name: "My files" }],
  origin_chat_id: null,
  origin_chat_owned: false,
};
const VERSIONS: LibraryVersionView[] = [
  {
    version: 2,
    file_id: "blob-2",
    size: 2048,
    title: null,
    reason: null,
    created_at: "2026-11-01T12:00:00Z",
    created_by: PERSON,
    made_by_onyx: false,
    restored_from_version: null,
    on_behalf_of: null,
  },
  {
    version: 1,
    file_id: "blob-1",
    size: 1024,
    title: null,
    reason: "First draft",
    created_at: "2026-10-01T12:00:00Z",
    created_by: null,
    made_by_onyx: true,
    restored_from_version: null,
    on_behalf_of: null,
  },
];

interface VersionsState {
  data: LibraryVersionView[] | undefined;
  error: Error | undefined;
}
let mockVersionsState: VersionsState = { data: VERSIONS, error: undefined };
const mockRefresh = jest.fn();
jest.mock("@/lib/library/hooks", () => ({
  useLibraryViewer: () => ({
    id: "u1",
    email: "owner@example.com",
    name: null,
  }),
  useRestoreLibraryVersion: jest.requireActual<
    typeof import("@/lib/library/hooks")
  >("@/lib/library/hooks").useRestoreLibraryVersion,
  useLibraryVersions: () => ({
    ...mockVersionsState,
    isLoading: mockVersionsState.data === undefined,
    isValidating: false,
    refresh: mockRefresh,
  }),
}));

/** The panel with its own restore, as the file page passes one. */
function Panel(
  props: Omit<ComponentProps<typeof LibraryVersionsPanel>, "restore">
) {
  const restore = useRestoreLibraryVersion(
    props.file.id,
    newestKnownVersion(props.file, mockVersionsState.data),
    props.requestedVersion
  );
  return <LibraryVersionsPanel {...props} restore={restore} />;
}

beforeEach(() => {
  mockVersionsState = { data: VERSIONS, error: undefined };
  mockTextOf = null;
  mockRefresh.mockReset();
  mockGo.mockReset();
  mockRestoreVersion.mockReset();
  mockRevalidate.mockReset().mockResolvedValue([]);
});

describe("LibraryVersionsPanel", () => {
  it("lists each version with its label, author, Open and Restore", () => {
    render(<Panel file={FILE} requestedVersion={null} />);

    const rows = screen.getAllByTestId("library-version-row");
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent("v2");
    expect(rows[0]).toHaveTextContent("owner@example.com");
    expect(rows[1]).toHaveTextContent("First draft");
    expect(rows[1]).toHaveTextContent("Onyx");
    expect(
      screen.getByRole("link", { name: "Open version 1" })
    ).toHaveAttribute("href", `/app/library/files/${FILE_ID}?version=1`);
    expect(
      screen.getByRole("link", { name: "Open version 1" })
    ).toHaveAccessibleDescription(/Onyx.*First draft/);
    expect(
      screen.queryByRole("button", { name: "Restore version 2" })
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Restore version 1" })
    ).toBeInTheDocument();
  });

  it("groups the versions by day", () => {
    const at = (daysAgo: number, hour: number) => {
      const date = new Date();
      date.setDate(date.getDate() - daysAgo);
      date.setHours(hour, 0, 0, 0);
      return date.toISOString();
    };
    mockVersionsState = {
      data: [
        { ...VERSIONS[0]!, version: 3, created_at: at(0, 11) },
        { ...VERSIONS[0]!, version: 2, created_at: at(0, 9) },
        { ...VERSIONS[1]!, version: 1, created_at: at(1, 23) },
      ],
      error: undefined,
    };
    render(
      <Panel file={{ ...FILE, newest_version: 3 }} requestedVersion={null} />
    );

    const today = screen.getByText("Today");
    const yesterday = screen.getByText("Yesterday");
    const rows = screen.getAllByTestId("library-version-row");
    const isBefore = (first: Element, second: Element) =>
      Boolean(
        first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING
      );
    expect(isBefore(today, rows[0]!)).toBe(true);
    expect(isBefore(rows[1]!, yesterday)).toBe(true);
    expect(isBefore(yesterday, rows[2]!)).toBe(true);
  });

  it("names the person that Onyx saved a version for", () => {
    mockVersionsState = {
      data: [
        {
          version: 1,
          file_id: "blob-1",
          size: 1024,
          title: null,
          reason: null,
          created_at: "2026-10-01T12:00:00Z",
          created_by: null,
          made_by_onyx: true,
          on_behalf_of: { id: "u2", email: "ana@example.com", name: "Ana" },
          restored_from_version: null,
        },
      ],
      error: undefined,
    };
    render(<Panel file={FILE} requestedVersion={null} />);

    const row = screen.getByTestId("library-version-row");
    expect(row).toHaveTextContent("Onyx for Ana");
    expect(row).not.toHaveTextContent("ana@example.com");
  });

  it("says which version a restore came from", () => {
    mockVersionsState = {
      data: [
        {
          ...VERSIONS[0]!,
          version: 3,
          created_by: { ...PERSON, name: "Ada Lovelace" },
          restored_from_version: 1,
        },
        ...VERSIONS,
      ],
      error: undefined,
    };
    render(
      <Panel file={{ ...FILE, newest_version: 3 }} requestedVersion={null} />
    );

    const rows = screen.getAllByTestId("library-version-row");
    expect(rows[0]).toHaveTextContent("Restored from v1");
    expect(rows[1]).toHaveTextContent("owner@example.com");
    expect(rows[1]).not.toHaveTextContent("Restored from");
  });

  it("tags the version on screen Shown instead of offering Open", () => {
    render(<Panel file={FILE} requestedVersion={1} />);

    const rows = screen.getAllByTestId("library-version-row");
    expect(rows[1]).toHaveTextContent("Shown");
    expect(screen.queryByRole("link", { name: "Open version 1" })).toBeNull();
    expect(
      screen.getByRole("link", { name: "Open version 2" })
    ).toHaveAttribute("href", `/app/library/files/${FILE_ID}`);
    expect(rows[0]).not.toHaveTextContent("Shown");
  });

  it("restores with the newest version it knows and refreshes the file", async () => {
    mockRestoreVersion.mockResolvedValue({ ...FILE, newest_version: 3 });
    const user = userEvent.setup();
    render(<Panel file={FILE} requestedVersion={1} />);

    await user.click(screen.getByRole("button", { name: "Restore version 1" }));

    expect(mockRestoreVersion).toHaveBeenCalledWith(FILE_ID, 1, 2);
    await waitFor(() => expect(mockRevalidate).toHaveBeenCalledWith([FILE_ID]));
    // The page showed v1, so it moves to the newest version.
    expect(mockGo).toHaveBeenCalledWith(`/app/library/files/${FILE_ID}`);
  });

  it("shows a reload message when the file changed first", async () => {
    mockRestoreVersion.mockRejectedValue(
      new FetchError("stale", 409, {
        error_code: "CONFLICT",
        current_version: 3,
      })
    );
    const user = userEvent.setup();
    const { rerender } = render(<Panel file={FILE} requestedVersion={null} />);

    await user.click(screen.getByRole("button", { name: "Restore version 1" }));

    expect(
      await screen.findByText("Changed since you opened it")
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Restore version 1" })
    ).toBeDisabled();

    // A reload that does not find the new version keeps the message.
    await user.click(screen.getByRole("button", { name: "Reload" }));
    expect(screen.getByText("Changed since you opened it")).toBeVisible();

    mockRevalidate.mockImplementation(async () => {
      mockVersionsState = {
        data: [{ ...VERSIONS[0]!, version: 3 }, ...VERSIONS],
        error: undefined,
      };
      rerender(<Panel file={FILE} requestedVersion={null} />);
      return [];
    });
    await user.click(screen.getByRole("button", { name: "Reload" }));
    await waitFor(() =>
      expect(screen.queryByText("Changed since you opened it")).toBeNull()
    );
    expect(mockRevalidate).toHaveBeenCalledWith([FILE_ID]);
  });

  it("does not go back to the file after the user left its page", async () => {
    let finish: () => void = () => {};
    mockRestoreVersion.mockReturnValue(
      new Promise((resolve) => {
        finish = () => resolve({ ...FILE, newest_version: 3 });
      })
    );
    const user = userEvent.setup();
    const { unmount } = render(<Panel file={FILE} requestedVersion={1} />);
    await user.click(screen.getByRole("button", { name: "Restore version 1" }));
    unmount();

    await act(async () => finish());
    expect(mockRevalidate).toHaveBeenCalledWith([FILE_ID]);
    expect(mockGo).not.toHaveBeenCalled();
  });

  it("moves to the plain page after a restore from ?version=<newest>", async () => {
    mockRestoreVersion.mockResolvedValue({ ...FILE, newest_version: 3 });
    const user = userEvent.setup();
    render(<Panel file={FILE} requestedVersion={2} />);

    await user.click(screen.getByRole("button", { name: "Restore version 1" }));

    await waitFor(() =>
      expect(mockGo).toHaveBeenCalledWith(`/app/library/files/${FILE_ID}`)
    );
  });

  it("offers Restore for the file's version when the list is ahead of it", () => {
    mockVersionsState = {
      data: [{ ...VERSIONS[0]!, version: 3 }, ...VERSIONS],
      error: undefined,
    };
    render(<Panel file={FILE} requestedVersion={null} />);

    const rows = screen.getAllByTestId("library-version-row");
    // The page still shows v2.
    expect(rows[1]).toHaveTextContent("Shown");
    expect(screen.getByRole("link", { name: "Open version 3" })).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Restore version 2" })
    ).toBeInTheDocument();
  });

  it("shows a loader while the versions load", () => {
    mockVersionsState = { data: undefined, error: undefined };
    render(<Panel file={FILE} requestedVersion={null} />);
    expect(screen.getByRole("status")).toBeInTheDocument();
    expect(screen.queryByTestId("library-version-row")).toBeNull();
  });

  it("offers Retry when the versions fail to load", async () => {
    mockVersionsState = { data: undefined, error: new Error("boom") };
    const user = userEvent.setup();
    render(<Panel file={FILE} requestedVersion={null} />);

    expect(
      screen.getByText("The versions could not be loaded.")
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(mockRefresh).toHaveBeenCalled();
  });

  it("compares a text version with the version on screen", async () => {
    const user = userEvent.setup();
    render(
      <Panel
        file={{ ...FILE, name: "plan.md", mime_type: "text/markdown" }}
        requestedVersion={null}
      />
    );

    // The version on screen compares with nothing newer.
    expect(
      screen.queryByRole("button", { name: /^Compare version 2/ })
    ).toBeNull();
    await user.click(
      screen.getByRole("button", { name: "Compare version 1 with version 2" })
    );

    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("Compare v1 with v2");
    const diff = within(dialog).getByTestId("library-version-compare");
    expect(diff).toHaveTextContent("v1 → v2");
    // The line only in v1 is removed, the line only in v2 added.
    expect(diff.querySelector('tr[data-kind="removed"]')).toHaveTextContent(
      "blob-1"
    );
    expect(diff.querySelector('tr[data-kind="added"]')).toHaveTextContent(
      "blob-2"
    );
    expect(diff.querySelector('tr[data-kind="context"]')).toHaveTextContent(
      "line one"
    );
  });

  it("shows the first lines of a very large compare", async () => {
    mockTextOf = (fileId) =>
      Array.from({ length: 2500 }, (_, n) => `${fileId} ${n}\n`).join("");
    render(
      <Panel
        file={{ ...FILE, name: "plan.md", mime_type: "text/markdown" }}
        requestedVersion={null}
      />
    );
    fireEvent.click(
      screen.getByRole("button", { name: "Compare version 1 with version 2" })
    );

    const diff = await screen.findByTestId("library-version-compare");
    expect(
      within(diff).getByText("Showing the first 2,000 lines.")
    ).toBeVisible();
    expect(diff.querySelectorAll('tr[data-kind="removed"]')).toHaveLength(2000);
    expect(diff.querySelectorAll('tr[data-kind="added"]')).toHaveLength(2000);
    // The counts are of the whole change.
    expect(within(diff).getByText("+2.5K")).toBeVisible();
  });

  it("compares the version on screen with the newest one", () => {
    render(
      <Panel
        file={{ ...FILE, name: "plan.md", mime_type: "text/markdown" }}
        requestedVersion={1}
      />
    );
    expect(
      screen.getByRole("button", { name: "Compare version 1 with version 2" })
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Compare version 2 with version 1" })
    ).toBeInTheDocument();
  });

  it("offers no Compare for a file that is not text", () => {
    render(<Panel file={FILE} requestedVersion={null} />);
    expect(screen.queryByRole("button", { name: /^Compare/ })).toBeNull();
  });

  it("links an Onyx version to its chat only when the viewer can read it", () => {
    mockVersionsState = {
      data: [
        { ...VERSIONS[0]!, chat_id: null },
        { ...VERSIONS[1]!, chat_id: "chat-1" },
      ],
      error: undefined,
    };
    render(<Panel file={FILE} requestedVersion={null} />);

    expect(
      screen.getByRole("link", { name: "Open the chat that made version 1" })
    ).toHaveAttribute("href", "/app?chatId=chat-1");
    expect(
      screen.queryByRole("link", { name: "Open the chat that made version 2" })
    ).toBeNull();
  });

  it("names each Onyx version the same way, and says You for the viewer", () => {
    mockVersionsState = {
      data: [
        {
          ...VERSIONS[0]!,
          version: 3,
          created_by: null,
          made_by_onyx: true,
          on_behalf_of: VIEWER,
        },
        { ...VERSIONS[0]!, created_by: VIEWER },
        VERSIONS[1]!,
      ],
      error: undefined,
    };
    render(
      <Panel file={{ ...FILE, newest_version: 3 }} requestedVersion={null} />
    );

    const rows = screen.getAllByTestId("library-version-row");
    expect(rows[0]).toHaveTextContent("Onyx for you");
    expect(rows[1]).toHaveTextContent("You");
    expect(rows[1]).not.toHaveTextContent("me@example.com");
    // A chat publish names no person: it names the owner, as v3 names one.
    expect(rows[2]).toHaveTextContent("Onyx for owner@example.com");
  });
});

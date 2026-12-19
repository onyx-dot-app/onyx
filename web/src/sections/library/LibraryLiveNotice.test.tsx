import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { liveEventOf } from "@/lib/library/live/feed";
import {
  feedEntry,
  LIVE_FILE,
  LIVE_FILE_ID,
} from "@/lib/library/live/testUtils";
import { useRestoreLibraryVersion } from "@/lib/library/hooks";
import { libraryFileHref } from "@/lib/library/paths";
import type {
  LibraryFeedEntryView,
  LibraryFileChangeView,
  UnitChange,
} from "@/lib/library/types";
import LibraryChangePanel from "@/sections/library/LibraryChangePanel";
import LibraryLiveNotice from "@/sections/library/LibraryLiveNotice";

jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({
    user: jest.requireActual<typeof import("@/lib/library/live/testUtils")>(
      "@/lib/library/live/testUtils"
    ).VIEWER,
  }),
}));

jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  useNavigation: () => ({
    go: jest.fn(),
    linkTo: (href: string) => ({ href, onClick: jest.fn() }),
  }),
}));

const mockRestoreVersion = jest.fn();
const mockRevalidate = jest.fn();
jest.mock("@/lib/library/api", () => ({
  restoreVersion: (...args: unknown[]) => mockRestoreVersion(...args),
  revalidateLibrary: (...args: unknown[]) => mockRevalidate(...args),
}));

const HOSTILE = '<img src=x onerror="alert(1)"> **bold** [x](javascript:1)';
// A right-to-left override, a zero-width space and a NUL-like control.
const BIDI = "‮evil​\u0007txt.exe";

function unit(overrides: Partial<UnitChange>): UnitChange {
  return {
    kind: "changed",
    key: "lines:1+1",
    anchor: null,
    label: null,
    before: null,
    after: null,
    ...overrides,
  };
}

function changeOf(
  changes: UnitChange[],
  total = changes.length
): LibraryFileChangeView {
  return {
    status: "SAVED",
    base_version: 3,
    merged_over_version: null,
    format_name: "markdown",
    purpose: null,
    changes,
    changes_total: total,
  };
}

function renderNotice(
  entries: LibraryFeedEntryView[],
  shownVersion: number,
  skipped = 0
) {
  const event = liveEventOf(LIVE_FILE_ID, 3, entries, skipped);
  const onDismiss = jest.fn();
  render(
    <LibraryLiveNotice
      fileId={LIVE_FILE_ID}
      event={event}
      view={event?.entry.version === shownVersion ? "changed" : "newerExists"}
      onDismiss={onDismiss}
    />
  );
  return onDismiss;
}

describe("LibraryLiveNotice", () => {
  it("is an empty polite status before a version arrives", () => {
    render(
      <LibraryLiveNotice
        fileId={LIVE_FILE_ID}
        event={null}
        view="none"
        onDismiss={jest.fn()}
      />
    );
    const status = screen.getByRole("status");
    expect(status).toHaveAttribute("aria-live", "polite");
    expect(status).toBeEmptyDOMElement();
  });

  it("says who Onyx acted for, the purpose and what changed", async () => {
    const user = setupUser();
    const onDismiss = renderNotice([feedEntry(4)], 4);

    const status = screen.getByRole("status");
    expect(status).toHaveTextContent("Onyx changed this file for Ana");
    expect(status).toHaveTextContent("Purpose of v4");
    // Only the text is in the status region: the controls are outside it.
    expect(within(status).queryByRole("button")).toBeNull();
    expect(status).not.toHaveTextContent("ana@example.com");
    expect(status).not.toHaveTextContent("new versions arrived");
    expect(screen.queryByTestId("library-change-panel")).toBeNull();

    const toggle = screen.getByRole("button", { name: "Show list of changes" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    await user.click(toggle);
    const panel = screen.getByTestId("library-change-panel");
    expect(panel).toHaveTextContent("Changes in v4");
    expect(panel).toHaveTextContent("Line 1");
    expect(
      screen.getByRole("button", { name: "Hide list of changes" })
    ).toHaveAttribute("aria-expanded", "true");

    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(onDismiss).toHaveBeenCalled();
  });

  it("shows the newest of several versions and says how many arrived", () => {
    renderNotice([feedEntry(4), feedEntry(5), feedEntry(6)], 6, 2);

    const status = screen.getByRole("status");
    expect(status).toHaveTextContent("Purpose of v6");
    expect(status).not.toHaveTextContent("Purpose of v4");
    expect(status).toHaveTextContent(
      "5 new versions arrived. This is the newest."
    );
  });

  it("names a person who saved a version, and Onyx with nobody behind it", () => {
    renderNotice(
      [
        feedEntry(4, {
          made_by_onyx: false,
          on_behalf_of: null,
          created_by: { id: "u3", email: "bo@example.com", name: null },
          change: null,
        }),
      ],
      4
    );
    expect(screen.getByRole("status")).toHaveTextContent(
      "bo@example.com saved a new version"
    );
    // An upload has no list of changes.
    expect(
      screen.queryByRole("button", { name: "Show list of changes" })
    ).toBeNull();
  });

  it("says a restore restored, not saved, a version", () => {
    renderNotice(
      [
        feedEntry(4, {
          made_by_onyx: false,
          on_behalf_of: null,
          created_by: { id: "u3", email: "bo@example.com", name: null },
          restored_from_version: 1,
          change: null,
        }),
      ],
      4
    );
    expect(screen.getByRole("status")).toHaveTextContent(
      "bo@example.com restored v1"
    );
  });

  it("offers no list for a change of the whole file", () => {
    renderNotice(
      [
        feedEntry(4, {
          change: changeOf([unit({ key: "file", label: "The file changed" })]),
        }),
      ],
      4
    );
    expect(screen.getByRole("status")).toHaveTextContent(
      "Onyx changed this file for Ana"
    );
    expect(
      screen.queryByRole("button", { name: "Show list of changes" })
    ).toBeNull();
  });

  it("says only Onyx for a version with no user behind it", () => {
    renderNotice([feedEntry(4, { on_behalf_of: null })], 4);
    const status = screen.getByRole("status");
    expect(status).toHaveTextContent("Onyx changed this file");
    expect(status).not.toHaveTextContent("Onyx changed this file for");
  });

  it("gives a person on an older version only a link to the newest", () => {
    renderNotice([feedEntry(4)], 3);

    const status = screen.getByRole("status");
    expect(status).toHaveTextContent("This file has a newer version");
    expect(status).not.toHaveTextContent("Onyx changed this file");
    expect(status).not.toHaveTextContent("Purpose of v4");
    expect(
      screen.queryByRole("button", { name: "Show list of changes" })
    ).toBeNull();
    expect(within(status).queryByRole("link")).toBeNull();
    expect(within(status).queryByRole("button")).toBeNull();
    expect(
      screen.getByRole("link", { name: "Open the newest version" })
    ).toHaveAttribute("href", libraryFileHref(LIVE_FILE_ID));
  });

  it("shows text from the file and the agent as text", async () => {
    const user = setupUser();
    const entry = feedEntry(4);
    renderNotice(
      [
        {
          ...entry,
          change: {
            ...changeOf([
              unit({ label: HOSTILE, before: HOSTILE, after: BIDI }),
            ]),
            purpose: HOSTILE,
          },
        },
      ],
      4
    );
    await user.click(
      screen.getByRole("button", { name: "Show list of changes" })
    );

    // The purpose, the label and the text before: each one as written.
    const hostile = screen.getAllByText(HOSTILE);
    expect(hostile).toHaveLength(3);
    expect(
      document.querySelector("img, strong, a[href^='javascript']")
    ).toBeNull();
    const after = screen.getByText(BIDI, { normalizer: (text) => text });
    // Each text from a file or an agent has its own direction, so a mark
    // stays inside.
    for (const text of [...hostile, after])
      expect(text.closest("[dir='auto']")).not.toBeNull();
  });
});

describe("LibraryChangePanel", () => {
  it("lists each kind with its text before and after", () => {
    render(
      <LibraryChangePanel
        version={7}
        change={changeOf([
          unit({ kind: "added", label: "Line 2", after: "new line" }),
          unit({ kind: "removed", key: "lines:5+1", before: "old line" }),
          unit({
            kind: "changed",
            label: "Sheet1, cell B7",
            before: "1",
            after: "2",
          }),
        ])}
      />
    );

    const rows = screen.getAllByTestId("library-change-row");
    expect(rows).toHaveLength(3);
    expect(rows[0]).toHaveTextContent("Added");
    expect(rows[0]).toHaveTextContent("Line 2");
    expect(rows[0]).toHaveTextContent("After");
    expect(rows[0]).not.toHaveTextContent("Before");
    // A unit with no label shows its key.
    expect(rows[1]).toHaveTextContent("Removed");
    expect(rows[1]).toHaveTextContent("lines:5+1");
    expect(rows[2]).toHaveTextContent("Changed");
    expect(rows[2]).toHaveTextContent("Sheet1, cell B7");
    expect(screen.queryByText(/more change/)).toBeNull();
  });

  it("shows an appended section, not the lines that stay the same", () => {
    const intro = Array.from({ length: 8 }, (_, i) => `Intro line ${i + 1}`);
    const before = intro.join("\n");
    const after = [...intro, "", "## Risks", "New risk text"].join("\n");
    render(
      <LibraryChangePanel
        version={4}
        change={changeOf([unit({ label: "Plan", before, after })])}
      />
    );

    const row = screen.getByTestId("library-change-row");
    const [beforeText, afterText] = within(row)
      .getAllByText(/Intro line 8/)
      .map((node) => node.textContent ?? "");
    expect(afterText).toContain("## Risks");
    expect(afterText).toContain("New risk text");
    expect(afterText).not.toContain("Intro line 1");
    expect(beforeText).not.toContain("Intro line 1");
    expect(beforeText).not.toEqual(afterText);
  });

  it("counts the changes that the server left out", () => {
    render(
      <LibraryChangePanel
        version={7}
        change={changeOf([unit({ after: "a" }), unit({ after: "b" })], 14)}
      />
    );
    expect(screen.getByText("and 12 more changes")).toBeVisible();
  });

  it("says only that the file changed for a whole-file change", () => {
    render(
      <LibraryChangePanel
        version={7}
        change={changeOf([unit({ key: "file", label: "The file changed" })])}
      />
    );
    expect(screen.getByText("The file changed")).toBeVisible();
    expect(screen.queryByTestId("library-change-row")).toBeNull();
  });
});

describe("LibraryLiveNotice details", () => {
  it("names the version and its time outside the status region", () => {
    renderNotice([feedEntry(4)], 4);
    const line = screen.getByTestId("library-live-version");
    expect(line).toHaveTextContent(/^v4 · Nov 4, 2026/);
    expect(screen.getByRole("status")).not.toHaveTextContent("v4 ·");
  });

  it("names the owner for an Onyx version with no person, as Versions does", () => {
    const event = liveEventOf(
      LIVE_FILE_ID,
      3,
      [feedEntry(4, { on_behalf_of: null })],
      0
    );
    render(
      <LibraryLiveNotice
        fileId={LIVE_FILE_ID}
        event={event}
        view="changed"
        owner={{ id: "u3", email: "dana@example.com", name: "Dana" }}
        onDismiss={jest.fn()}
      />
    );
    expect(screen.getByRole("status")).toHaveTextContent(
      "Onyx changed this file for Dana"
    );
  });

  it("restores the version before the change for an editor", async () => {
    mockRestoreVersion.mockResolvedValue({ ...LIVE_FILE, newest_version: 5 });
    mockRevalidate.mockResolvedValue([]);
    const user = setupUser();
    const event = liveEventOf(LIVE_FILE_ID, 3, [feedEntry(4)], 0);
    function Notice() {
      const control = useRestoreLibraryVersion(LIVE_FILE_ID, 4, null);
      return (
        <LibraryLiveNotice
          fileId={LIVE_FILE_ID}
          event={event}
          view="changed"
          restore={{ version: 3, control }}
          onDismiss={jest.fn()}
        />
      );
    }
    render(<Notice />);

    await user.click(
      screen.getByRole("button", {
        name: "Restore version 3, the version before this change",
      })
    );
    expect(mockRestoreVersion).toHaveBeenCalledWith(LIVE_FILE_ID, 3, 4);
    await waitFor(() =>
      expect(mockRevalidate).toHaveBeenCalledWith([LIVE_FILE_ID])
    );
  });

  it("explains the marks only while the file shows them", () => {
    const event = liveEventOf(LIVE_FILE_ID, 3, [feedEntry(4)], 0);
    const { rerender } = render(
      <LibraryLiveNotice
        fileId={LIVE_FILE_ID}
        event={event}
        view="changed"
        marked
        onDismiss={jest.fn()}
      />
    );
    const legend = screen.getByTestId("library-live-legend");
    expect(legend).toHaveTextContent("Marks in the file:");
    expect(legend).toHaveTextContent("Added");
    expect(legend).toHaveTextContent("Changed");
    expect(legend).toHaveTextContent("Removed");

    rerender(
      <LibraryLiveNotice
        fileId={LIVE_FILE_ID}
        event={event}
        view="changed"
        onDismiss={jest.fn()}
      />
    );
    expect(screen.queryByTestId("library-live-legend")).toBeNull();
  });

  it("floats over the document, so it takes no place in the page", () => {
    renderNotice([feedEntry(4)], 4);
    expect(screen.getByTestId("library-live-notice")).toHaveClass(
      "absolute",
      "pointer-events-none"
    );
  });
});

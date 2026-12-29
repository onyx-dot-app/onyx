import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import { SWR_KEYS } from "@/lib/swr-keys";
import { IncognitoProvider, useIncognito } from "@/providers/IncognitoProvider";
import { fileResponse } from "@tests/setup/fileResponse";
import {
  type Packet,
  PacketType,
  type PublishedFile,
} from "@/app/app/services/streamingModels";
import {
  type BackendChatSession,
  ChatSessionSharedStatus,
  type Message,
} from "@/app/app/types";
import {
  openBrowserInChat,
  useChatSessionStore,
  useRightPanelShown,
  useSourcesShown,
} from "@/app/app/stores/useChatSessionStore";
import {
  RIGHT_PANEL_BROWSER_TAB,
  RIGHT_PANEL_FILES_TAB,
  RIGHT_PANEL_SOURCES_TAB,
  type ChatRightPanelAction,
} from "@/lib/chat/rightPanel";
import { fetchWebSocketToken, pageIsFramed } from "@/lib/websocketToken";
import { AppWorkspaceElementsContext } from "@/layouts/chromes/AppWorkspace";
import {
  type ComponentProps,
  type ReactNode,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  RootLayout,
  RootLayoutRightPanelSlotContext,
  toast,
} from "@opal/layouts";
import { SidePanel } from "@/sections/side-panel/SidePanel";
import {
  CHAT_FILES_PANEL,
  CurrentChatRightPanel,
  openPublishedFileInChat,
} from "@/sections/chat/ChatRightPanel";
import { PublishedFileCards } from "@/sections/chat/PublishedFileCards";
import { PublishedFilesPanelContext } from "@/lib/chat/filesPanel";
import { fetchChatFile } from "@/lib/chat/svc";
import { startChatLoad } from "@/lib/chat/publishedFiles";
import type { AppSettings } from "@/lib/settings/types";

const mockPanelRenders = jest.fn();
jest.mock("@/sections/side-panel/SidePanel", () => {
  const actual = jest.requireActual<
    typeof import("@/sections/side-panel/SidePanel")
  >("@/sections/side-panel/SidePanel");
  return {
    SidePanel: (props: ComponentProps<typeof SidePanel>) => {
      mockPanelRenders();
      return actual.SidePanel(props);
    },
  };
});
// The "+" menu offers the browser; Chrome is available while a test turns it on
let mockChromeAvailable = false;
jest.mock("@/lib/settings/hooks", () => {
  const actual = jest.requireActual<typeof import("@/lib/settings/hooks")>(
    "@/lib/settings/hooks"
  );
  return {
    ...actual,
    useSettings: (): AppSettings => ({
      ...actual.useSettings(),
      chat_browser_available: true,
      chrome_browser_available: mockChromeAvailable,
    }),
  };
});
// Marks the globe and the agent icon that browser tabs show
jest.mock("@opal/icons", () => ({
  ...jest.requireActual("@opal/icons"),
  SvgGlobe: () => <svg data-testid="globe-icon" />,
  SvgAgent: () => <svg data-testid="agent-icon" />,
}));
// A page in a frame sends a one-use token on its browser websockets
jest.mock("@/lib/websocketToken", () => ({
  fetchWebSocketToken: jest.fn(() => Promise.resolve("token")),
  pageIsFramed: jest.fn(() => false),
}));
jest.mock("@/lib/chat/svc", () => ({
  ...jest.requireActual("@/lib/chat/svc"),
  fetchChatFile: jest.fn(),
}));

const REPORT: PublishedFile = {
  file_id: "file-1",
  name: "report.md",
  title: "Q3 report",
  path: "/home/onyx/report.md",
  display_path: "report.md",
  size: 10,
  mime_type: "text/markdown",
  artifact_id: "artifact-report",
  version: 1,
  thumbnail_file_id: null,
  chat_id: null,
};
const CHART: PublishedFile = {
  ...REPORT,
  file_id: "file-2",
  name: "chart.md",
  title: "Chart",
  path: "/home/onyx/chart.md",
  display_path: "chart.md",
  artifact_id: "artifact-chart",
};
/** Version `version` of the report, saved as file `file-v<version>`. */
const reportVersion = (version: number, title = REPORT.title) => ({
  ...REPORT,
  file_id: `file-v${version}`,
  title,
  version,
});

/** The artifact route's newest version of the report: a Library file with
 * `inLibrary`, else a file that only the chat holds. */
function reportArtifact(inLibrary: boolean) {
  return {
    ...reportVersion(1),
    chat_id: "chat-1",
    access: "owner",
    library: inLibrary
      ? {
          id: "artifact-report",
          name: "report.md",
          folder_id: "root-1",
          newest_version: 1,
          file_id: "file-v1",
          size: 10,
          mime_type: "text/markdown",
          updated_at: "2026-11-01T12:00:00Z",
          searchable: true,
          breadcrumb: [{ id: "root-1", name: "My files" }],
          origin_chat_id: "chat-1",
          origin_chat_owned: true,
        }
      : null,
  };
}

function markdownResponse(): Response {
  const headers: Record<string, string> = {
    "Content-Type": "text/markdown",
    "Content-Disposition": 'attachment; filename="report.md"',
  };
  const response: Pick<Response, "headers" | "blob" | "body"> = {
    headers: { get: (name: string) => headers[name] ?? null } as Headers,
    blob: async () =>
      ({
        text: async () => "Revenue grew.",
        type: "text/markdown",
      }) as unknown as Blob,
    body: null,
  };
  return response as unknown as Response;
}

/**
 * The replies' cards and the chat page's right panel, wired to the store, in
 * an app chrome workspace of `workspaceWidth`, or one not measured yet.
 * Without `retrieval`, the page hides a panel that shows Sources.
 */
function Chat({
  replies,
  workspaceWidth = 0,
  retrieval = true,
  incognito = false,
}: {
  replies: PublishedFile[][];
  workspaceWidth?: number;
  retrieval?: boolean;
  incognito?: boolean;
}) {
  const sourcesOpen = useSourcesShown();
  const panelOpen = useRightPanelShown();
  const workspace = useRef<HTMLDivElement>(null);
  const page = useRef<HTMLDivElement>(null);
  const [panelToggleSlot, setPanelToggleSlot] = useState<HTMLElement | null>(
    null
  );
  const elements = useMemo(
    () => ({
      workspace,
      page,
      panelToggleSlot,
      headerTitleSlot: null,
    }),
    [panelToggleSlot]
  );
  return (
    <IncognitoProvider>
      {incognito && <IncognitoOn />}
      <AppWorkspaceElementsContext.Provider value={elements}>
        <div ref={workspace} data-workspace-width={workspaceWidth}>
          <div ref={setPanelToggleSlot} />
          <PublishedFilesPanelContext.Provider
            value={{ ...CHAT_FILES_PANEL, chatId: "session" }}
          >
            <div ref={page} data-testid="page">
              {replies.map((files, index) => (
                <PublishedFileCards key={index} files={files} />
              ))}
            </div>
            <CurrentChatRightPanel
              open={panelOpen && (retrieval || !sourcesOpen)}
              sources={SOURCES}
              hasSources
            />
          </PublishedFilesPanelContext.Provider>
        </div>
      </AppWorkspaceElementsContext.Provider>
    </IncognitoProvider>
  );
}

function IncognitoOn() {
  const { setIncognitoEnabled } = useIncognito();
  useEffect(() => setIncognitoEnabled(true), [setIncognitoEnabled]);
  return null;
}

const SOURCES = <p>Cited documents</p>;

/** Renders the chat and lets its incognito availability read settle. */
async function renderChat(replies: PublishedFile[][]) {
  setReplies(replies);
  const view = render(<Chat replies={replies} />);
  await act(async () => {});
  return view;
}

/** Applies `action` and lets the tooltip of the tab it focuses settle. */
async function update(action: ChatRightPanelAction) {
  await act(async () =>
    useChatSessionStore.getState().updateCurrentRightPanel(action)
  );
}

/** Saves replies that published `replies`, one answer each. */
function setReplies(replies: PublishedFile[][]) {
  const messages = replies.map(
    (files, index): Message => ({
      nodeId: index + 1,
      messageId: index + 1,
      type: "assistant",
      message: "",
      files: [],
      packets: [
        {
          placement: { turn_index: 0, tab_index: 0 },
          obj: { type: PacketType.PUBLISH_FILES_END, files, error: null },
        },
      ],
      toolCall: null,
      parentNodeId: null,
    })
  );
  useChatSessionStore
    .getState()
    .updateSessionMessageTree(
      "session",
      new Map(messages.map((message) => [message.nodeId, message]))
    );
}

/** Applies a load whose list is `listed` and whose packets publish `replies`. */
function applyLoad(listed: PublishedFile[], replies: PublishedFile[][]) {
  const load: BackendChatSession = {
    chat_session_id: "session",
    description: "Chat",
    persona_id: 0,
    persona_name: "Assistant",
    messages: [],
    time_created: new Date().toISOString(),
    time_updated: new Date().toISOString(),
    shared_status: ChatSessionSharedStatus.Private,
    current_temperature_override: null,
    current_reasoning_effort_override: null,
    owner_name: null,
    packets: replies.map((files) => [
      {
        placement: { turn_index: 0, tab_index: 0 },
        obj: { type: PacketType.PUBLISH_FILES_END, files, error: null },
      },
    ]),
    published_files: listed,
  };
  act(() =>
    useChatSessionStore
      .getState()
      .applyLoadedSession("session", load, startChatLoad(undefined), {})
  );
}

function panel() {
  return useChatSessionStore.getState().sessions.get("session")!.rightPanel;
}

beforeAll(() => {
  Object.defineProperty(window.URL, "createObjectURL", {
    configurable: true,
    value: () => "blob:report",
  });
  Object.defineProperty(window.URL, "revokeObjectURL", {
    configurable: true,
    value: () => undefined,
  });
});

beforeEach(() => {
  sessionStorage.clear();
  useChatSessionStore.setState({
    sessions: new Map(),
    currentSessionId: "session",
  });
  // A loaded chat that is not incognito
  useChatSessionStore.getState().createSession("session", { incognito: false });
  mockFetch({ [SWR_KEYS.incognitoAvailability]: { available: false } });
  jest.mocked(fetchChatFile).mockResolvedValue(markdownResponse());
  jest
    .spyOn(HTMLElement.prototype, "getBoundingClientRect")
    .mockImplementation(function (this: HTMLElement) {
      const width = Number(this.dataset.workspaceWidth ?? 0);
      return DOMRect.fromRect({ x: 0, y: 0, width, height: 0 });
    });
});

afterEach(() => {
  jest.restoreAllMocks();
});

const preview = (title: string) =>
  screen.findByRole("region", { name: `Preview of ${title}` });

test("a reply's card opens its file in its own tab, in place of Sources", async () => {
  await renderChat([[REPORT]]);
  await update({ type: "showTab", tabId: RIGHT_PANEL_SOURCES_TAB });
  expect(screen.getByText("Cited documents")).toBeVisible();

  const card = screen.getByRole("button", { name: "Preview report.md" });
  await act(async () => {
    card.focus();
    card.click();
  });

  const region = await preview("Q3 report");
  expect(region).toHaveFocus();
  expect(screen.getByRole("tab", { name: "Q3 report" })).toHaveAttribute(
    "aria-selected",
    "true"
  );
  expect(screen.queryByText("Cited documents")).toBeNull();
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("the preview of a Library file links to its Library page from the panel's header", async () => {
  const libraryId = "0b8f1c2e-5d4a-4c1b-9a7e-3f2d1c0b9a8e";
  mockFetch({
    [SWR_KEYS.incognitoAvailability]: { available: false },
    [SWR_KEYS.libraryDrives]: [{ id: "root-1", name: "My files" }],
    [SWR_KEYS.chatArtifact(libraryId, null)]: {
      library: {
        id: libraryId,
        name: "report.md",
        folder_id: "root-1",
        newest_version: 1,
        file_id: "file-1",
        size: 10,
        mime_type: "text/markdown",
        updated_at: "2026-11-01T12:00:00Z",
        searchable: true,
        breadcrumb: [{ id: "root-1", name: "My files" }],
        origin_chat_id: null,
      },
    },
  });
  await renderChat([[{ ...REPORT, artifact_id: libraryId }]]);
  const card = await screen.findByRole("button", {
    name: "Preview report.md",
  });
  await act(async () => card.click());
  await preview("Q3 report");

  const panel = screen.getByRole("complementary");
  const panelLink = await within(panel).findByRole("link", {
    name: "Open in Library",
  });
  expect(panelLink).toHaveAttribute("href", `/app/library/files/${libraryId}`);
  expect(within(panel).getByTestId("url-bar-pill")).toHaveTextContent(
    "My files › report.md"
  );

  await update({
    type: "openFile",
    file: { ...REPORT, artifact_id: libraryId },
    pinned: true,
  });
  await waitFor(() =>
    expect(panelLink).toHaveAttribute(
      "href",
      `/app/library/files/${libraryId}?version=${REPORT.version}`
    )
  );
});

test("the preview of a file that is not in the Library has no Library link", async () => {
  await renderChat([[REPORT]]);
  await act(async () => {
    screen.getByRole("button", { name: "Preview report.md" }).click();
  });
  await preview("Q3 report");

  expect(
    within(screen.getByRole("complementary")).queryByRole("link", {
      name: "Open in Library",
    })
  ).toBeNull();
});

test("a reply shows five cards, and its view-all button shows the Files list", async () => {
  const files = Array.from({ length: 7 }, (_, index) => ({
    ...REPORT,
    file_id: `file-${index}`,
    name: `report-${index}.md`,
    title: `Report ${index}`,
    path: `/home/onyx/report-${index}.md`,
    display_path: `report-${index}.md`,
    artifact_id: `artifact-${index}`,
  }));
  await renderChat([files]);
  expect(screen.getAllByRole("button", { name: /^Preview / })).toHaveLength(5);
  expect(screen.queryByText("Report 5")).toBeNull();

  await act(async () => {
    screen.getByRole("button", { name: "View all 7 files" }).click();
  });
  expect(screen.getByRole("button", { name: "Open Report 6" })).toBeVisible();
});

test("Escape after a card in a new chat goes back to the Files list, not to Sources", async () => {
  await renderChat([[REPORT]]);
  await act(async () => {
    screen.getByRole("button", { name: "Preview report.md" }).click();
  });
  fireEvent.keyDown(await preview("Q3 report"), { key: "Escape" });

  expect(screen.queryByText("Cited documents")).toBeNull();
  expect(screen.getByRole("button", { name: "Open Q3 report" })).toHaveFocus();
});

test("an older version's card opens that version in the artifact's tab, which says so", async () => {
  const older = reportVersion(1, "Draft report");
  const newer = reportVersion(2, "Final report");
  await renderChat([[older], [newer]]);
  const cards = screen.getAllByRole("button", { name: "Preview report.md" });

  await act(async () => {
    cards[0]!.click();
  });
  expect(await preview("Draft report")).toBeVisible();
  expect(fetchChatFile).toHaveBeenLastCalledWith(
    "file-v1",
    "original",
    expect.any(AbortSignal)
  );
  // The name shows apart from the sentence, so a U+202E or right-to-left
  // name cannot reorder the version
  const tab = screen.getByRole("tab", { name: "Draft report (v1 of 2)" });
  expect(tab.querySelector("bdi")).toHaveTextContent(/^Draft report$/);
  expect(tab).toHaveTextContent(/^Draft report \(v1 of 2\)$/);

  // The newest version's card takes the same tab, without a label
  await act(async () => {
    cards[1]!.click();
  });
  expect(await preview("Final report")).toBeVisible();
  expect(fetchChatFile).toHaveBeenLastCalledWith(
    "file-v2",
    "original",
    expect.any(AbortSignal)
  );
  expect(panel().tabs.filter((tab) => typeof tab === "object")).toHaveLength(1);
  expect(screen.getByRole("tab", { name: "Final report" })).toBeVisible();
  expect(screen.queryByRole("tab", { name: /v\d of/ })).toBeNull();
});

test("a file tab takes the name that a reload lists after a rename, also on an older version", async () => {
  const first = { ...reportVersion(1), title: null };
  const second = { ...reportVersion(2), title: null };
  await renderChat([[first], [second]]);
  applyLoad([second], [[first], [second]]);
  await update({ type: "openFile", file: second, pinned: false });
  expect(screen.getByRole("tab", { name: "report.md" })).toBeVisible();

  await act(async () => {
    applyLoad([{ ...second, name: "summary.md" }], [[first], [second]]);
  });
  expect(screen.getByRole("tab", { name: "summary.md" })).toBeVisible();
  expect(
    screen.getByRole("region", { name: "Preview of summary.md" })
  ).toBeInTheDocument();

  await update({ type: "openFile", file: first, pinned: true });
  expect(
    screen.getByRole("tab", { name: "summary.md (v1 of 2)" })
  ).toBeVisible();
  expect(screen.queryByRole("tab", { name: /report\.md/ })).toBeNull();
});

test("an open tab follows the newest version after a reload and a live publish; a pinned tab keeps its version", async () => {
  const first = reportVersion(1);
  await renderChat([[first]]);
  applyLoad([first], [[first]]);
  await update({ type: "showFiles" });
  await act(async () => {
    screen.getByRole("button", { name: "Open Q3 report" }).click();
  });
  await preview("Q3 report");
  expect(fetchChatFile).toHaveBeenLastCalledWith(
    "file-v1",
    "original",
    expect.any(AbortSignal)
  );

  await act(async () => {
    applyLoad([reportVersion(2)], [[first]]);
  });
  expect(fetchChatFile).toHaveBeenLastCalledWith(
    "file-v2",
    "original",
    expect.any(AbortSignal)
  );
  expect(
    document.querySelector('[data-published-preview="file-v2"]')
  ).not.toBeNull();

  await act(async () => {
    setReplies([[first], [reportVersion(3)]]);
  });
  expect(fetchChatFile).toHaveBeenLastCalledWith(
    "file-v3",
    "original",
    expect.any(AbortSignal)
  );
  expect(screen.getByRole("tab", { name: "Q3 report" })).toBeVisible();

  // The first card pins the tab to its version, through later publishes
  await act(async () => openPublishedFileInChat(first));
  expect(
    screen.getByRole("tab", { name: "Q3 report (v1 of 3)" })
  ).toBeVisible();
  await act(async () => {
    setReplies([[first], [reportVersion(3)], [reportVersion(4)]]);
  });
  expect(
    screen.getByRole("tab", { name: "Q3 report (v1 of 4)" })
  ).toBeVisible();
  expect(fetchChatFile).toHaveBeenLastCalledWith(
    "file-v1",
    "original",
    expect.any(AbortSignal)
  );
});

test("a shown tab follows a version that another chat saves; a pinned tab keeps its version", async () => {
  const first = reportVersion(1);
  mockFetch({
    [SWR_KEYS.incognitoAvailability]: { available: false },
    [SWR_KEYS.chatArtifact("artifact-report", null)]: reportArtifact(true),
    [SWR_KEYS.libraryFeed("artifact-report", 1)]: {
      newest_version: 2,
      entries: [],
      skipped: 0,
    },
    [SWR_KEYS.chatArtifact("artifact-report", 2)]: {
      ...reportVersion(2),
      chat_id: "other-chat",
      access: "file_only",
      library: null,
    },
  });
  await renderChat([[first]]);
  applyLoad([first], [[first]]);
  await update({ type: "showFiles" });
  await act(async () => {
    screen.getByRole("button", { name: "Open Q3 report" }).click();
  });

  await waitFor(() =>
    expect(fetchChatFile).toHaveBeenLastCalledWith(
      "file-v2",
      "original",
      expect.any(AbortSignal)
    )
  );
  expect(screen.getByRole("tab", { name: "Q3 report" })).toBeVisible();

  await act(async () => openPublishedFileInChat(first, true));
  expect(fetchChatFile).toHaveBeenLastCalledWith(
    "file-v1",
    "original",
    expect.any(AbortSignal)
  );
});

test("a shown tab of a file that only the chat holds does not read the Library feed", async () => {
  const first = reportVersion(1);
  const feedUrl = SWR_KEYS.libraryFeed("artifact-report", 1);
  const fetchMock = mockFetch({
    [SWR_KEYS.incognitoAvailability]: { available: false },
    [SWR_KEYS.chatArtifact("artifact-report", null)]: reportArtifact(false),
    [feedUrl]: { newest_version: 2, entries: [], skipped: 0 },
  });
  await renderChat([[first]]);
  applyLoad([first], [[first]]);
  await update({ type: "showFiles" });
  await act(async () => {
    screen.getByRole("button", { name: "Open Q3 report" }).click();
  });
  await waitFor(() =>
    expect(fetchMock.mock.calls.map(([input]) => String(input))).toContain(
      SWR_KEYS.chatArtifact("artifact-report", null)
    )
  );
  await act(async () => {});

  expect(fetchMock.mock.calls.map(([input]) => String(input))).not.toContain(
    feedUrl
  );
  expect(fetchChatFile).toHaveBeenLastCalledWith(
    "file-v1",
    "original",
    expect.any(AbortSignal)
  );
});

test("a tab keeps the version it followed while another tab shows", async () => {
  const first = reportVersion(1);
  mockFetch({
    [SWR_KEYS.incognitoAvailability]: { available: false },
    [SWR_KEYS.chatArtifact("artifact-report", null)]: reportArtifact(true),
    [SWR_KEYS.libraryFeed("artifact-report", 1)]: {
      newest_version: 2,
      entries: [],
      skipped: 0,
    },
    [SWR_KEYS.chatArtifact("artifact-report", 2)]: {
      ...reportVersion(2),
      chat_id: "other-chat",
      access: "file_only",
      library: null,
    },
  });
  await renderChat([[first]]);
  applyLoad([first], [[first]]);
  await update({ type: "showFiles" });
  await act(async () => {
    screen.getByRole("button", { name: "Open Q3 report" }).click();
  });
  await waitFor(() =>
    expect(fetchChatFile).toHaveBeenLastCalledWith(
      "file-v2",
      "original",
      expect.any(AbortSignal)
    )
  );
  const loads = jest.mocked(fetchChatFile).mock.calls.length;

  await act(async () => screen.getByRole("tab", { name: "Files" }).click());
  act(() => screen.getByRole("tab", { name: "Q3 report" }).click());
  await act(async () => {});
  expect(jest.mocked(fetchChatFile).mock.calls.slice(loads)).toEqual([]);
});

test("a tab that moves to a new version starts a fresh preview and stops the old download", async () => {
  const photo = (version: number): PublishedFile => ({
    ...reportVersion(version),
    name: "photo.png",
    path: "/home/onyx/photo.png",
    display_path: "photo.png",
    mime_type: "image/png",
  });
  // The first version's download never ends
  jest
    .mocked(fetchChatFile)
    .mockImplementation((fileId) =>
      fileId === "file-v1"
        ? new Promise(() => undefined)
        : Promise.resolve(fileResponse("png", "image/png", "photo.png"))
    );
  await renderChat([[photo(1)]]);
  await act(async () => {
    screen.getByRole("button", { name: "Preview photo.png" }).click();
  });
  await preview("Q3 report");
  const firstDownload = jest
    .mocked(fetchChatFile)
    .mock.calls.find(([fileId]) => fileId === "file-v1")?.[2];
  expect(firstDownload?.aborted).toBe(false);

  await act(async () => {
    setReplies([[photo(1)], [photo(2)]]);
  });
  await waitFor(() => expect(firstDownload?.aborted).toBe(true));
  fireEvent.error(
    await within(await preview("Q3 report")).findByRole("img", {
      name: "photo.png",
    })
  );
  expect(await screen.findByText("Cannot preview this file")).toBeVisible();

  await act(async () => {
    setReplies([[photo(1)], [photo(2)], [photo(3)]]);
  });
  expect(
    await within(await preview("Q3 report")).findByRole("img", {
      name: "photo.png",
    })
  ).toBeVisible();
  expect(screen.queryByText("Cannot preview this file")).toBeNull();
});

test("several files open, switch and close as tabs", async () => {
  await renderChat([[REPORT, CHART]]);
  await update({ type: "showFiles" });
  await act(async () => {
    screen.getByRole("button", { name: "Open Q3 report" }).click();
  });
  act(() => screen.getByRole("tab", { name: "Files" }).click());
  await act(async () => {
    screen.getByRole("button", { name: "Open Chart" }).click();
  });
  expect(await preview("Chart")).toBeVisible();

  // Switching back keeps the first file's viewer: it does not load again,
  // and a tab switch leaves focus on the tab strip.
  const loads = jest.mocked(fetchChatFile).mock.calls.length;
  const reportTab = screen.getByRole("tab", { name: "Q3 report" });
  reportTab.focus();
  await act(async () => {
    reportTab.click();
  });
  expect(await preview("Q3 report")).toBeVisible();
  expect(jest.mocked(fetchChatFile).mock.calls).toHaveLength(loads);
  expect(reportTab).toHaveFocus();

  await act(async () => {
    screen.getByRole("button", { name: "Close Q3 report" }).click();
  });
  expect(screen.queryByRole("tab", { name: "Q3 report" })).toBeNull();
  expect(screen.getByRole("tab", { name: "Chart" })).toHaveAttribute(
    "aria-selected",
    "true"
  );
});

test("only file tabs move, and the strip announces only real moves", async () => {
  await renderChat([[REPORT, CHART]]);
  await update({ type: "showFiles" });
  await act(async () => openPublishedFileInChat(REPORT));
  await update({ type: "showTab", tabId: RIGHT_PANEL_SOURCES_TAB });
  await act(async () => openPublishedFileInChat(CHART));
  const fileTabs = () => panel().tabs.filter((tab) => typeof tab === "object");
  const order = fileTabs();
  const moved = () => screen.queryByText(/^Tab moved to position/);

  // A file tab cannot move before the fixed tabs, and they cannot move
  fireEvent.keyDown(screen.getByRole("tab", { name: "Q3 report" }), {
    key: "ArrowLeft",
    altKey: true,
  });
  fireEvent.keyDown(screen.getByRole("tab", { name: "Sources" }), {
    key: "ArrowRight",
    altKey: true,
  });
  expect(fileTabs()).toEqual(order);
  expect(moved()).toBeNull();

  // A drag cannot drop a file tab on a fixed tab. Every tab measures zero
  // here, so the drop lands on the first droppable tab.
  const mouse = (type: string, target: EventTarget, clientX: number) => {
    act(() => {
      target.dispatchEvent(
        new MouseEvent(type, { bubbles: true, button: 0, clientX })
      );
    });
  };
  // After a drag, dnd-kit stops document clicks for 50ms. The fake clock ends
  // that here, not in the next test.
  jest.useFakeTimers();
  try {
    mouse("mousedown", screen.getByRole("tab", { name: "Q3 report" }), 0);
    mouse("mousemove", document, -20);
    mouse("mouseup", document, -20);
    act(() => jest.advanceTimersByTime(50));
  } finally {
    jest.useRealTimers();
  }
  expect(fileTabs()).toEqual(order);
  expect(moved()).toBeNull();

  fireEvent.keyDown(screen.getByRole("tab", { name: "Q3 report" }), {
    key: "ArrowRight",
    altKey: true,
  });
  // Alt+arrow passes a fixed tab to the next file tab, as a drop on it does
  expect(fileTabs()).toEqual([...order].reverse());
  expect(screen.getAllByRole("tab").map((tab) => tab.textContent)).toEqual([
    "Files",
    "Sources",
    "Chart",
    "Q3 report",
  ]);
  expect(moved()).toHaveTextContent("Tab moved to position 4 of 4");
});

test("tabs switch between Files, Sources and a file, and the Sources control opens Sources", async () => {
  await renderChat([[REPORT]]);
  await act(async () => openPublishedFileInChat(REPORT));
  expect(await preview("Q3 report")).toBeVisible();
  await update({ type: "showTab", tabId: RIGHT_PANEL_SOURCES_TAB });
  act(() => screen.getByRole("tab", { name: "Q3 report" }).click());

  act(() => screen.getByRole("tab", { name: "Sources" }).click());
  expect(screen.getByText("Cited documents")).toBeVisible();
  act(() => screen.getByRole("tab", { name: "Files" }).click());
  expect(screen.queryByText("Cited documents")).toBeNull();
  expect(screen.getByRole("button", { name: "Open Q3 report" })).toBeVisible();

  await update({ type: "showTab", tabId: RIGHT_PANEL_SOURCES_TAB });
  expect(screen.getByText("Cited documents")).toBeVisible();
});

test("a full panel makes the page inert and takes focus out of it, until Escape restores it", async () => {
  setReplies([[REPORT]]);
  render(<Chat replies={[[REPORT]]} workspaceWidth={1200} />);
  await update({ type: "showFiles" });
  const card = screen.getByRole("button", { name: "Preview report.md" });
  card.focus();

  await update({ type: "setMode", mode: "full" });
  expect(screen.getByTestId("page").inert).toBe(true);
  expect(screen.getByRole("button", { name: "Toggle panel" })).toHaveFocus();

  fireEvent.keyDown(document.body, { key: "Escape" });
  expect(panel().mode).toBe("medium");
  expect(screen.getByTestId("page").inert).toBe(false);
});

test("the panel sits over the workspace's end beside the page's reserve, and fills the workspace at full size", async () => {
  setReplies([[REPORT]]);
  render(<Chat replies={[[REPORT]]} workspaceWidth={1200} />);
  await update({ type: "showFiles" });
  const box = screen
    .getByRole("complementary", { name: "Files" })
    .closest<HTMLElement>("[tabindex]")!;
  const reserve = box.parentElement!;
  const geometry = () => ({
    over: box.classList.contains("absolute") && box.classList.contains("end-0"),
    width: box.style.width,
    reserve: reserve.style.width,
  });
  const medium = { over: true, width: "600px", reserve: "600px" };
  expect(geometry()).toEqual(medium);

  await update({ type: "setMode", mode: "full" });
  expect(geometry()).toEqual({ ...medium, width: "100%" });

  fireEvent.keyDown(document.body, { key: "Escape" });
  expect(geometry()).toEqual(medium);
});

test("closing a panel that covers a narrow chat returns focus to the card that opened it", async () => {
  setReplies([[REPORT]]);
  render(<Chat replies={[[REPORT]]} workspaceWidth={600} />);
  // Opened before, the panel knows the width when it opens: it covers the
  // page in the same render
  await update({ type: "showFiles" });
  await update({ type: "closePanel" });
  const card = screen.getByRole("button", { name: "Preview report.md" });
  await act(async () => {
    card.focus();
    card.click();
  });
  await preview("Q3 report");
  expect(screen.getByTestId("page").inert).toBe(true);

  await update({ type: "closePanel" });
  expect(screen.getByTestId("page").inert).toBe(false);
  expect(card).toHaveFocus();
});

test("on a narrow workspace, which hides the size button, Escape first closes the open file", async () => {
  setReplies([[REPORT]]);
  render(<Chat replies={[[REPORT]]} workspaceWidth={600} />);
  await act(async () => openPublishedFileInChat(REPORT));
  await update({ type: "setMode", mode: "full" });
  const region = await preview("Q3 report");
  expect(screen.queryByRole("button", { name: "Expand panel" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Restore panel" })).toBeNull();
  expect(screen.getByTestId("page").inert).toBe(true);

  fireEvent.keyDown(region, { key: "Escape" });
  expect(screen.queryByRole("tab", { name: "Q3 report" })).toBeNull();
});

const panelMode = () =>
  useChatSessionStore.getState().sessions.get("session")?.rightPanel.mode;

/** Saves a question and a reply that published the report and asks to run
 *  `tools`. */
function setApprovalReply(tools: string[]) {
  const question: Message = {
    nodeId: 1,
    messageId: 1,
    type: "user",
    message: "Check both sites",
    files: [],
    packets: [],
    toolCall: null,
    parentNodeId: null,
    latestChildNodeId: 2,
    childrenNodeIds: [2],
  };
  const reply: Message = {
    nodeId: 2,
    messageId: 2,
    type: "assistant",
    message: "",
    files: [],
    packets: [
      {
        placement: { turn_index: 0, tab_index: 0 },
        obj: {
          type: PacketType.PUBLISH_FILES_END,
          files: [REPORT],
          error: null,
        },
      },
      ...tools.map(
        (tool): Packet => ({
          placement: { turn_index: 1, tab_index: 0 },
          obj: {
            type: PacketType.TOOL_APPROVAL_REQUEST,
            approval_id: tool,
            tool_call_id: `call-${tool}`,
            tool_name: tool,
            display_name: tool,
            arguments: {},
            agent_name: null,
          },
        })
      ),
    ],
    toolCall: null,
    parentNodeId: 1,
  };
  act(() =>
    useChatSessionStore.getState().updateSessionMessageTree(
      "session",
      new Map([
        [1, question],
        [2, reply],
      ])
    )
  );
}

test("a new approval closes a panel that covers a narrow chat, once", async () => {
  setApprovalReply([]);
  render(<Chat replies={[[REPORT]]} workspaceWidth={390} />);
  await update({ type: "showFiles" });
  expect(screen.getByTestId("page").inert).toBe(true);

  setApprovalReply(["sandbox_browser"]);
  await waitFor(() => expect(panelMode()).toBe("closed"));

  // The user opens the panel again over the waiting card: it stays open
  await update({ type: "showFiles" });
  setApprovalReply(["sandbox_browser"]);
  await act(async () => {});
  expect(panelMode()).toBe("medium");

  setApprovalReply(["sandbox_browser", "web_search"]);
  await waitFor(() => expect(panelMode()).toBe("closed"));
});

test("a new approval keeps a panel open beside a wide chat", async () => {
  setApprovalReply([]);
  render(<Chat replies={[[REPORT]]} workspaceWidth={1200} />);
  await update({ type: "showFiles" });

  setApprovalReply(["sandbox_browser"]);
  await act(async () => {});
  expect(panelMode()).toBe("medium");
});

test("files of one shown name show their paths", async () => {
  const draft = {
    ...REPORT,
    file_id: "file-draft",
    path: "/home/onyx/drafts/report.md",
    display_path: "drafts/report.md",
    artifact_id: "artifact-draft",
  };
  const older = reportVersion(1, "Q2 report");
  const newest = reportVersion(2);
  await renderChat([[older], [draft, newest]]);
  await update({ type: "showFiles" });
  expect(
    screen.getByRole("button", { name: "Open drafts/report.md" })
  ).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Open report.md" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "Open Q2 report" })).toBeNull();

  await act(async () => openPublishedFileInChat(draft));
  await act(async () => openPublishedFileInChat(newest));

  expect(screen.getByRole("tab", { name: "drafts/report.md" })).toHaveAttribute(
    "dir",
    "auto"
  );
  expect(screen.getByRole("tab", { name: "report.md" })).toBeInTheDocument();
  await preview("Q3 report");
});

test("Escape from an older version's preview focuses its artifact's tile", async () => {
  const older = reportVersion(1, "Q2 report");
  await renderChat([[older], [reportVersion(2)]]);
  await act(async () => openPublishedFileInChat(older));
  fireEvent.keyDown(await preview("Q2 report"), { key: "Escape" });

  expect(screen.getByRole("button", { name: "Open Q3 report" })).toHaveFocus();
});

test("Escape from a preview without a tile focuses the Files tab, and the next Escape closes the panel", async () => {
  const pathless = { ...REPORT, file_id: "file-pathless", title: "Pathless" };
  await renderChat([[pathless]]);
  applyLoad([], [[pathless]]);
  await act(async () => openPublishedFileInChat(pathless));
  fireEvent.keyDown(await preview("Pathless"), { key: "Escape" });

  const filesTab = screen.getByRole("tab", { name: "Files" });
  expect(filesTab).toHaveFocus();
  fireEvent.keyDown(filesTab, { key: "Escape" });
  expect(panel().mode).toBe("closed");
});

test("a card opened after a tab moves takes focus to its preview", async () => {
  await renderChat([[REPORT, CHART]]);
  await act(async () => openPublishedFileInChat(REPORT));
  await act(async () => openPublishedFileInChat(CHART));
  await preview("Chart");
  fireEvent.keyDown(screen.getByRole("tab", { name: "Q3 report" }), {
    key: "ArrowRight",
    altKey: true,
  });

  const card = screen.getByRole("button", { name: "Preview report.md" });
  await act(async () => {
    card.focus();
    card.click();
  });
  expect(await preview("Q3 report")).toHaveFocus();
});

test("a card of the file that the panel shows already takes focus to its preview, and Escape closes the tab", async () => {
  await renderChat([[REPORT]]);
  await act(async () => openPublishedFileInChat(REPORT));
  const region = await preview("Q3 report");

  const card = screen.getByRole("button", { name: "Preview report.md" });
  await act(async () => {
    card.focus();
    card.click();
  });
  expect(region).toHaveFocus();
  fireEvent.keyDown(region, { key: "Escape" });
  expect(screen.queryByRole("tab", { name: "Q3 report" })).toBeNull();
  expect(screen.getByRole("tab", { name: "Files" })).toBeInTheDocument();
});

test("a draft that a card opens takes focus to its tab", async () => {
  await renderChat([[REPORT]]);
  const card = screen.getByRole("button", { name: "Preview report.md" });
  await act(async () => {
    card.focus();
    CHAT_FILES_PANEL.showDraft?.({
      id: "d1",
      name: "duck.md",
      fileId: null,
      focus: true,
    });
  });
  expect(screen.getByRole("tab", { name: "duck.md" })).toHaveFocus();
});

test("a file that opens while the person types leaves focus in the text", async () => {
  await renderChat([[REPORT, CHART]]);
  const composer = document.createElement("div");
  composer.setAttribute("contenteditable", "true");
  composer.tabIndex = 0;
  document.body.append(composer);
  try {
    composer.focus();
    await act(async () => openPublishedFileInChat(REPORT));
    await preview("Q3 report");
    expect(composer).toHaveFocus();
    await act(async () => openPublishedFileInChat(REPORT));
    expect(composer).toHaveFocus();
  } finally {
    composer.remove();
  }
});

test("a card that opens another version of the shown artifact takes focus to its preview; a new version that the tab follows does not", async () => {
  const older = reportVersion(1, "Draft report");
  const newer = reportVersion(2, "Final report");
  await renderChat([[older], [newer]]);
  const cards = screen.getAllByRole("button", { name: "Preview report.md" });
  await act(async () => {
    cards[1]!.focus();
    cards[1]!.click();
  });
  expect(await preview("Final report")).toHaveFocus();

  await act(async () => {
    cards[0]!.focus();
    cards[0]!.click();
  });
  expect(await preview("Draft report")).toHaveFocus();

  await act(async () => {
    cards[1]!.focus();
    cards[1]!.click();
  });
  expect(await preview("Final report")).toHaveFocus();

  cards[0]!.focus();
  await act(async () => {
    setReplies([[older], [newer], [reportVersion(3, "Revised report")]]);
  });
  await preview("Revised report");
  expect(cards[0]).toHaveFocus();
});

test("a tab of a version newer than the listed one shows that version, without a label", async () => {
  // The newest version's object is missing, so the server lists the older
  const older = reportVersion(1);
  const newer = reportVersion(2);
  await renderChat([[older], [newer]]);
  applyLoad([older], [[older], [newer]]);

  await act(async () => openPublishedFileInChat(newer));
  expect(screen.getByRole("tab", { name: "Q3 report" })).toBeInTheDocument();
  expect(screen.queryByRole("tab", { name: /v\d of/ })).toBeNull();
  await preview("Q3 report");
  expect(fetchChatFile).toHaveBeenLastCalledWith(
    "file-v2",
    "original",
    expect.any(AbortSignal)
  );
});

test("the keyboard and a double click resize the panel and keep the width for the chat", async () => {
  setReplies([[REPORT]]);
  render(<Chat replies={[[REPORT]]} workspaceWidth={1000} />);
  await update({ type: "showFiles" });
  const handle = screen.getByRole("separator", { name: "Resize panel" });
  expect(handle).toHaveAttribute("aria-valuenow", "500");

  fireEvent.keyDown(handle, { key: "ArrowLeft" });
  expect(panel().proportion).toBeCloseTo(0.52);
  fireEvent.keyDown(handle, { key: "ArrowRight", shiftKey: true });
  expect(panel().proportion).toBeCloseTo(0.44);
  fireEvent.doubleClick(handle);
  expect(panel().proportion).toBe(0.5);
});

/** An answer delta, which replaces the message tree and its packets. */
function streamDelta() {
  act(() => {
    const tree = useChatSessionStore
      .getState()
      .sessions.get("session")!.messageTree;
    const message = tree.get(1)!;
    useChatSessionStore.getState().updateSessionMessageTree(
      "session",
      new Map([
        [
          1,
          {
            ...message,
            packets: [
              ...message.packets,
              {
                placement: { turn_index: 1, tab_index: 0 },
                obj: { type: PacketType.MESSAGE_DELTA, content: "Done" },
              },
            ],
          },
        ],
      ])
    );
  });
}

function StreamingPage() {
  useChatSessionStore(
    (state) => state.sessions.get(state.currentSessionId ?? "")?.messageTree
  );
  const filesOpen = useRightPanelShown();
  const rightPanel = useMemo(
    () => (
      <CurrentChatRightPanel open={filesOpen} sources={SOURCES} hasSources />
    ),
    [filesOpen]
  );
  return <RootLayout.RightPanel>{rightPanel}</RootLayout.RightPanel>;
}

/**
 * The app chrome: it shows the right panel slot that the page fills, in the
 * workspace that the panel shares with the page.
 */
function Chrome({
  children,
  onRender,
}: {
  children: ReactNode;
  onRender?: () => void;
}) {
  const [slot, setSlot] = useState<ReactNode>(null);
  const workspace = useRef<HTMLDivElement>(null);
  const page = useRef<HTMLDivElement>(null);
  const [panelToggleSlot, setPanelToggleSlot] = useState<HTMLElement | null>(
    null
  );
  const elements = useMemo(
    () => ({
      workspace,
      page,
      panelToggleSlot,
      headerTitleSlot: null,
    }),
    [panelToggleSlot]
  );
  onRender?.();
  return (
    <IncognitoProvider>
      <RootLayoutRightPanelSlotContext.Provider value={setSlot}>
        <AppWorkspaceElementsContext.Provider value={elements}>
          <div ref={workspace} data-workspace-width={1000}>
            <div ref={setPanelToggleSlot} />
            <div ref={page}>{children}</div>
            <div data-testid="slot">{slot}</div>
          </div>
        </AppWorkspaceElementsContext.Provider>
      </RootLayoutRightPanelSlotContext.Provider>
    </IncognitoProvider>
  );
}

test("a streamed packet that changes no file or tab does not render the panel", async () => {
  setReplies([[REPORT]]);
  render(
    <Chrome>
      <StreamingPage />
    </Chrome>
  );
  await act(async () => openPublishedFileInChat(REPORT));
  await preview("Q3 report");
  const before = mockPanelRenders.mock.calls.length;

  streamDelta();
  expect(mockPanelRenders.mock.calls).toHaveLength(before);
});

test("streamed packets, the Files search and a resize do not render the app chrome that holds the panel", async () => {
  setReplies([[REPORT]]);
  const chromeRenders = jest.fn();
  render(
    <Chrome onRender={chromeRenders}>
      <StreamingPage />
    </Chrome>
  );
  await act(async () => openPublishedFileInChat(REPORT));
  await preview("Q3 report");
  expect(
    within(screen.getByTestId("slot")).getByRole("tab", { name: "Q3 report" })
  ).toBeInTheDocument();
  const before = chromeRenders.mock.calls.length;

  for (let delta = 0; delta < 200; delta++) streamDelta();
  act(() => screen.getByRole("tab", { name: "Files" }).click());
  const search = screen.getByRole("searchbox", { name: "Search files" });
  for (const query of ["r", "re", "rep", "repo", "repor", "report"])
    fireEvent.change(search, { target: { value: query } });
  class TestPointerEvent extends MouseEvent {
    pointerId: number;
    constructor(type: string, init: PointerEventInit = {}) {
      super(type, init);
      this.pointerId = init.pointerId ?? 0;
    }
  }
  const pointerEvent = Object.getOwnPropertyDescriptor(window, "PointerEvent");
  Object.defineProperty(window, "PointerEvent", {
    configurable: true,
    value: TestPointerEvent,
  });
  const handle = screen.getByRole("separator", { name: "Resize panel" });
  Object.assign(handle, {
    setPointerCapture: () => undefined,
    hasPointerCapture: () => false,
  });
  try {
    fireEvent.pointerDown(handle, { button: 0, pointerId: 1, clientX: 500 });
    fireEvent.pointerMove(handle, { pointerId: 1, clientX: 450 });
    fireEvent.pointerUp(handle, { pointerId: 1, clientX: 450 });
  } finally {
    if (pointerEvent)
      Object.defineProperty(window, "PointerEvent", pointerEvent);
    else Reflect.deleteProperty(window, "PointerEvent");
  }
  expect(panel().proportion).toBeCloseTo(0.55);
  expect(chromeRenders.mock.calls.length - before).toBe(0);
});

test("a closed panel does not watch the workspace's width, and measures it again on opening", async () => {
  const observers: { callback: ResizeObserverCallback; target: Element }[] = [];
  jest.spyOn(window, "ResizeObserver").mockImplementation(
    (callback) =>
      ({
        observe: (target: Element) => observers.push({ callback, target }),
        unobserve: () => undefined,
        disconnect: () => {
          observers.splice(
            0,
            observers.length,
            ...observers.filter((entry) => entry.callback !== callback)
          );
        },
      }) as unknown as ResizeObserver
  );
  setReplies([[REPORT]]);
  const view = render(<Chat replies={[[REPORT]]} workspaceWidth={1000} />);
  await update({ type: "showFiles" });
  await update({ type: "closePanel" });
  expect(
    observers.filter(
      ({ target }) =>
        target instanceof HTMLElement && target.dataset.workspaceWidth
    )
  ).toHaveLength(0);
  const before = mockPanelRenders.mock.calls.length;

  for (let width = 900; width < 960; width++)
    act(() => {
      for (const { callback, target } of observers)
        if (target instanceof HTMLElement && target.dataset.workspaceWidth)
          callback(
            [
              {
                target,
                contentRect: DOMRect.fromRect({ width }),
              } as unknown as ResizeObserverEntry,
            ],
            {} as ResizeObserver
          );
    });
  expect(mockPanelRenders.mock.calls.length - before).toBe(0);

  view.container
    .querySelector<HTMLElement>("[data-workspace-width]")!
    .setAttribute("data-workspace-width", "1200");
  await update({ type: "showFiles" });
  expect(
    screen.getByRole("separator", { name: "Resize panel" })
  ).toHaveAttribute("aria-valuemax", "800");
});

test("the Files search filters the tiles, and a file published later is marked new", async () => {
  const view = await renderChat([[REPORT]]);
  await update({ type: "showFiles" });
  // A file listed when the panel first opened is not new.
  expect(screen.queryByRole("img", { name: "New or updated" })).toBeNull();

  act(() => setReplies([[REPORT], [CHART]]));
  await act(async () => view.rerender(<Chat replies={[[REPORT], [CHART]]} />));
  expect(screen.getAllByRole("img", { name: "New or updated" })).toHaveLength(
    1
  );

  await act(async () =>
    fireEvent.change(screen.getByRole("searchbox", { name: "Search files" }), {
      target: { value: "chart" },
    })
  );
  expect(screen.queryByRole("button", { name: "Open Q3 report" })).toBeNull();
  expect(screen.getByRole("button", { name: "Open Chart" })).toBeVisible();

  // The search matches the path as shown, without bidi controls
  const odd = {
    ...CHART,
    file_id: "file-odd",
    title: "Odd",
    artifact_id: "artifact-odd",
    display_path: "drafts/\u202Eodd.md",
  };
  act(() => setReplies([[REPORT], [CHART, odd]]));
  await act(async () =>
    view.rerender(<Chat replies={[[REPORT], [CHART, odd]]} />)
  );
  await act(async () =>
    fireEvent.change(screen.getByRole("searchbox", { name: "Search files" }), {
      target: { value: "drafts/odd" },
    })
  );
  expect(screen.getByRole("button", { name: "Open Odd" })).toBeVisible();
});

test("a panel open before the chat loads counts the loaded files as seen", async () => {
  // A reloaded chat restores its open panel before its load arrives
  useChatSessionStore.setState({ sessions: new Map() });
  useChatSessionStore.getState().createSession("session");
  await update({ type: "showFiles" });
  const view = await renderChat([]);

  act(() => {
    useChatSessionStore.getState().initializeSession("session");
    setReplies([[REPORT]]);
  });
  view.rerender(<Chat replies={[[REPORT]]} />);
  expect(screen.getByRole("button", { name: "Open Q3 report" })).toBeVisible();
  expect(screen.queryByRole("img", { name: "New or updated" })).toBeNull();
});

test("a card opens its own file, also one that the Files list does not hold", async () => {
  // A file saved without an artifact: the server's list leaves it out, so
  // the Files list does not show it
  const pathless = {
    ...REPORT,
    file_id: "file-pathless",
    title: "Pathless",
    artifact_id: null,
    version: null,
    thumbnail_file_id: null,
    chat_id: null,
  };
  await renderChat([[pathless]]);
  applyLoad([], [[pathless]]);
  await update({ type: "showFiles" });
  expect(screen.getByRole("tab", { name: "Files" })).toHaveAttribute(
    "aria-selected",
    "true"
  );
  expect(screen.queryByRole("button", { name: "Open Pathless" })).toBeNull();

  await act(async () => {
    screen.getByRole("button", { name: "Preview report.md" }).click();
  });

  expect(await preview("Pathless")).toBeVisible();
  expect(fetchChatFile).toHaveBeenLastCalledWith(
    "file-pathless",
    "original",
    expect.any(AbortSignal)
  );
  expect(screen.getByRole("tab", { name: "Pathless" })).toHaveAttribute(
    "aria-selected",
    "true"
  );
});

test("a card saved without an artifact shares its listed file's tab, and Escape returns to the tile", async () => {
  const card = { ...REPORT, artifact_id: null, version: null };
  await renderChat([[card]]);
  applyLoad([REPORT], [[card]]);
  await act(async () => openPublishedFileInChat(card));
  await preview("Q3 report");
  await update({ type: "showTab", tabId: "files" });
  await act(async () => {
    screen.getByRole("button", { name: "Open Q3 report" }).click();
  });

  expect(panel().tabs.filter((tab) => typeof tab === "object")).toEqual([
    { file: REPORT, pinned: false },
  ]);
  fireEvent.keyDown(await preview("Q3 report"), { key: "Escape" });
  expect(screen.getByRole("button", { name: "Open Q3 report" })).toHaveFocus();
});

test("an open tab that moves to a new version marks that version seen", async () => {
  const first = reportVersion(1);
  await renderChat([[first]]);
  await update({ type: "showFiles" });
  await act(async () => {
    screen.getByRole("button", { name: "Open Q3 report" }).click();
  });
  await preview("Q3 report");

  await act(async () => {
    setReplies([[first], [reportVersion(2)]]);
  });
  expect(fetchChatFile).toHaveBeenLastCalledWith(
    "file-v2",
    "original",
    expect.any(AbortSignal)
  );
  expect(panel().seenFileIds).toContain("file-v2");
  await update({ type: "showTab", tabId: "files" });
  expect(screen.queryByRole("img", { name: "New or updated" })).toBeNull();
});

const panelToggle = () => screen.getByRole("button", { name: "Toggle panel" });

test("the panel toggle shows in a chat without files and opens and closes the panel", async () => {
  await renderChat([]);

  expect(panelToggle()).toHaveAttribute("aria-expanded", "false");
  // Closed, the toggle comes before the page in keyboard order
  expect(
    panelToggle().compareDocumentPosition(screen.getByTestId("page")) &
      Node.DOCUMENT_POSITION_FOLLOWING
  ).toBeTruthy();
  act(() => panelToggle().click());
  expect(panel().mode).toBe("medium");
  const filesTab = screen.getByRole("tab", { name: "Files" });
  expect(filesTab).toHaveAttribute("aria-selected", "true");
  expect(screen.getByText("This chat has no files yet")).toBeVisible();
  expect(panelToggle()).toHaveAttribute("aria-expanded", "true");
  // Open, it comes before the panel's tabs
  expect(
    panelToggle().compareDocumentPosition(filesTab) &
      Node.DOCUMENT_POSITION_FOLLOWING
  ).toBeTruthy();

  act(() => panelToggle().click());
  expect(panel().mode).toBe("closed");
  expect(panelToggle()).toHaveAttribute("aria-expanded", "false");
  expect(panelToggle()).toHaveFocus();
});

test("closing with the toggle focuses the toggle, not the element that had focus at opening", async () => {
  await renderChat([[REPORT]]);
  screen.getByRole("button", { name: "Preview report.md" }).focus();
  act(() => panelToggle().click());
  act(() => panelToggle().click());
  expect(panel().mode).toBe("closed");
  expect(panelToggle()).toHaveFocus();
});

test("the panel toggle closes the panel also from Sources", async () => {
  await renderChat([[REPORT]]);
  await update({ type: "showTab", tabId: RIGHT_PANEL_SOURCES_TAB });

  act(() => panelToggle().click());
  expect(panel().mode).toBe("closed");
});

test("the panel toggle opens Files in one click when the page hides Sources", async () => {
  setReplies([[REPORT]]);
  render(<Chat replies={[[REPORT]]} retrieval={false} />);
  // The stored state shows Sources, which the page hides without retrieval
  await update({ type: "showTab", tabId: RIGHT_PANEL_SOURCES_TAB });
  expect(panelToggle()).toHaveAttribute("aria-expanded", "false");

  act(() => panelToggle().click());
  expect(panelToggle()).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByRole("tab", { name: "Files" })).toHaveAttribute(
    "aria-selected",
    "true"
  );
});

test("reload on the Files list loads the list, keeps the open file, and is off while it runs", async () => {
  await renderChat([[REPORT]]);
  applyLoad([REPORT], [[REPORT]]);
  await act(async () => {
    screen.getByRole("button", { name: "Preview report.md" }).click();
  });
  expect(await preview("Q3 report")).toBeVisible();
  const fileLoads = jest.mocked(fetchChatFile).mock.calls.length;

  let respond: (response: Response) => void = () => undefined;
  const page = new Promise<Response>((resolve) => {
    respond = resolve;
  });
  const fetchPage = jest
    .spyOn(global, "fetch")
    .mockImplementation(async (input) => {
      const url = String(input);
      if (url === SWR_KEYS.incognitoAvailability)
        return new Response(JSON.stringify({ available: false }));
      if (url === SWR_KEYS.libraryFeed("artifact-report", 1))
        return new Response(
          JSON.stringify({ newest_version: 1, entries: [], skipped: 0 })
        );
      return page;
    });
  const pageCalls = () =>
    fetchPage.mock.calls.filter(([url]) =>
      String(url).startsWith("/api/chat/get-chat-session/")
    );
  // A file tab has no reload: it would read as a reload of the file.
  expect(screen.queryByRole("button", { name: "Refresh files" })).toBeNull();
  act(() => screen.getByRole("tab", { name: "Files" }).click());
  const reload = screen.getByRole("button", { name: "Refresh files" });
  await act(async () => reload.click());
  expect(reload).toBeDisabled();
  expect(reload).toHaveAttribute("aria-busy", "true");
  expect(pageCalls()).toEqual([
    [
      expect.stringMatching(/^\/api\/chat\/get-chat-session\/session\?limit=/),
      expect.objectContaining({ cache: "no-store" }),
    ],
  ]);

  await act(async () =>
    respond(
      new Response(
        JSON.stringify({ packets: [], published_files: [CHART, REPORT] })
      )
    )
  );
  expect(reload).toBeEnabled();
  expect(screen.getByRole("button", { name: "Open Chart" })).toBeVisible();
  // The file's tab keeps its file, not loaded again
  act(() => screen.getByRole("tab", { name: "Q3 report" }).click());
  expect(await preview("Q3 report")).toBeVisible();
  expect(jest.mocked(fetchChatFile).mock.calls.length).toBe(fileLoads);
});

test("a reload that fails says so and keeps the list", async () => {
  await renderChat([[REPORT]]);
  applyLoad([REPORT], [[REPORT]]);
  await update({ type: "showFiles" });
  const toastError = jest.spyOn(toast, "error");
  jest
    .spyOn(global, "fetch")
    .mockResolvedValue(new Response("", { status: 500 }));
  jest.spyOn(console, "error").mockImplementation(() => undefined);

  const reload = screen.getByRole("button", { name: "Refresh files" });
  await act(async () => reload.click());
  expect(toastError).toHaveBeenCalledWith(
    "Could not reload the files. Try again."
  );
  expect(reload).toBeEnabled();
  expect(screen.getByRole("button", { name: "Open Q3 report" })).toBeVisible();
});

test("a file tab's URL bar shows its path and the preview's actions", async () => {
  await renderChat([[REPORT]]);
  await act(async () => {
    screen.getByRole("button", { name: "Preview report.md" }).click();
  });
  const shown = await preview("Q3 report");
  expect(screen.getByTestId("url-bar-pill")).toHaveTextContent("report.md");
  const bar = screen.getByTestId("url-bar-pill").parentElement!;
  expect(
    await within(bar).findByRole("link", { name: "Download" })
  ).toBeVisible();
  // Every file type has the same actions: a download, and no copy or source.
  expect(
    within(bar).queryByRole("button", { name: "Copy content" })
  ).toBeNull();
  expect(within(bar).queryByRole("button", { name: "Show source" })).toBeNull();
  expect(within(shown).queryByRole("link", { name: "Download" })).toBeNull();
});

describe("a document's tab", () => {
  // A citation's ID carries the chat file after its source prefix
  const DOCUMENT = {
    document_id: "FILE_CONNECTOR__file-doc",
    semantic_identifier: "notes.md",
  };
  const tabNames = () =>
    within(screen.getByRole("tablist"))
      .getAllByRole("tab")
      .map((tab) => tab.getAttribute("aria-label") ?? tab.textContent);

  test("opens after the open tabs, shows the preview, and has a URL bar with its name and no reload", async () => {
    await renderChat([[REPORT]]);
    await act(async () => openPublishedFileInChat(REPORT));
    expect(await preview("Q3 report")).toBeVisible();

    await update({ type: "openDocument", document: DOCUMENT });
    expect(tabNames()).toEqual(["Files", "Q3 report", "notes.md"]);
    const tab = screen.getByRole("tab", { name: "notes.md" });
    expect(tab).toHaveAttribute("aria-selected", "true");

    const tabPanel = screen.getByRole("tabpanel", { name: "notes.md" });
    expect(
      await within(tabPanel).findByRole("region", {
        name: "Preview of notes.md",
      })
    ).toBeVisible();
    expect(fetchChatFile).toHaveBeenLastCalledWith(
      "file-doc",
      "original",
      expect.any(AbortSignal)
    );
    expect(screen.queryByText("Cannot preview this file")).toBeNull();

    expect(screen.getByTestId("url-bar-pill")).toHaveTextContent("notes.md");
    expect(screen.queryByRole("searchbox")).toBeNull();
    expect(screen.queryByRole("button", { name: "Refresh files" })).toBeNull();

    await act(async () => {
      screen.getByRole("button", { name: "Close notes.md" }).click();
    });
    expect(tabNames()).toEqual(["Files", "Q3 report"]);
    expect(screen.getByRole("tab", { name: "Q3 report" })).toHaveAttribute(
      "aria-selected",
      "true"
    );
  });

  test("an opening from outside the panel focuses its preview, and Escape closes the tab, not the panel", async () => {
    await renderChat([[REPORT]]);
    await act(async () => openPublishedFileInChat(REPORT));
    expect(await preview("Q3 report")).toBeVisible();

    await update({ type: "openDocument", document: DOCUMENT });
    const region = await preview("notes.md");
    expect(region).toHaveFocus();

    fireEvent.keyDown(region, { key: "Escape" });
    expect(tabNames()).toEqual(["Files", "Q3 report"]);
    expect(panel().mode).not.toBe("closed");
  });

  test("previews the file the backend gives, whatever the document's ID", async () => {
    await renderChat([[REPORT]]);
    await update({
      type: "openDocument",
      document: {
        document_id: "zip-metadata-id__part",
        semantic_identifier: "notes.md",
        file_id: "stored-file",
      },
    });
    await preview("notes.md");
    expect(fetchChatFile).toHaveBeenLastCalledWith(
      "stored-file",
      "original",
      expect.any(AbortSignal)
    );
  });

  test("focus goes to the shown tab's preview when a hidden tab previews the same file", async () => {
    await renderChat([[REPORT]]);
    await act(async () => openPublishedFileInChat(REPORT));
    expect(await preview("Q3 report")).toBeVisible();

    await update({
      type: "openDocument",
      document: {
        document_id: `FILE_CONNECTOR__${REPORT.file_id}`,
        semantic_identifier: "Cited report",
      },
    });
    expect(await preview("Cited report")).toHaveFocus();
  });

  test("puts its preview's actions in the URL bar and names the panel after the document", async () => {
    await renderChat([[REPORT]]);
    await update({ type: "openDocument", document: DOCUMENT });
    const tabPanel = screen.getByRole("tabpanel", { name: "notes.md" });
    await within(tabPanel).findByRole("region", {
      name: "Preview of notes.md",
    });

    const bar = screen.getByTestId("url-bar-pill").parentElement!;
    expect(
      await within(bar).findByRole("link", { name: "Download" })
    ).toBeVisible();
    expect(
      within(tabPanel).queryByRole("link", { name: "Download" })
    ).toBeNull();
    expect(
      screen.getByRole("complementary", { name: "notes.md" })
    ).toBeInTheDocument();
  });

  test("does not mark the listed files seen", async () => {
    await renderChat([[REPORT]]);
    await update({ type: "openDocument", document: DOCUMENT });
    expect(panel().seenInitialized).toBe(false);
    expect(panel().seenFileIds).toEqual([]);

    await update({ type: "showTab", tabId: "files" });
    expect(panel().seenInitialized).toBe(true);
    expect(panel().seenFileIds).toEqual([REPORT.file_id]);
  });

  test("on Sources, the URL bar is the Sources search", async () => {
    await renderChat([[REPORT]]);
    await update({ type: "showTab", tabId: RIGHT_PANEL_SOURCES_TAB });
    expect(screen.queryByRole("button", { name: "Refresh files" })).toBeNull();
    fireEvent.change(
      screen.getByRole("searchbox", { name: "Search sources" }),
      {
        target: { value: "roadmap" },
      }
    );
    expect(panel().sourcesSearch).toBe("roadmap");
    expect(panel().search).toBe("");
  });
});

// The chat browser's websocket, which a test drives by hand
class FakeSocket extends EventTarget {
  static instances: FakeSocket[] = [];
  readyState = 0;
  binaryType = "blob";
  sent: unknown[] = [];
  constructor(readonly url: string) {
    super();
    FakeSocket.instances.push(this);
  }
  send(data: string) {
    this.sent.push(JSON.parse(data));
  }
  close() {
    this.readyState = 3;
  }
  open() {
    this.readyState = 1;
    this.dispatchEvent(new Event("open"));
  }
  receive(message: object) {
    this.dispatchEvent(
      Object.assign(new Event("message"), { data: JSON.stringify(message) })
    );
  }
}

const PAGE = {
  id: "t1",
  url: "https://example.com/",
  title: "Example Domain",
  loading: false,
  dialog: null,
};
// A page without a title shows its host
const DOCS_PAGE = {
  ...PAGE,
  id: "t2",
  url: "https://docs.example.org/guide",
  title: "",
};

describe("the chat's browser", () => {
  const originalWebSocket = globalThis.WebSocket;
  // The view's sockets, apart from the checks for a running browser
  const viewSockets = () =>
    FakeSocket.instances.filter((ws) => !ws.url.includes("resume=true"));
  const socket = () => {
    const last = viewSockets().at(-1);
    if (!last) throw new Error("The panel opened no websocket");
    return last;
  };
  const flush = () => act(async () => undefined);
  const receive = (message: object) => act(() => socket().receive(message));
  const globeOf = (tab: HTMLElement) =>
    tab
      .closest<HTMLElement>('[role="presentation"]')
      ?.querySelector('[data-testid="globe-icon"]');

  beforeEach(() => {
    FakeSocket.instances = [];
    Object.defineProperty(globalThis, "WebSocket", {
      configurable: true,
      writable: true,
      value: FakeSocket,
    });
    jest.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
  });
  afterEach(() => {
    Object.defineProperty(globalThis, "WebSocket", {
      configurable: true,
      writable: true,
      value: originalWebSocket,
    });
  });

  test("the agent's browser_open shows the browser, whose pages are tabs with a globe beside Files", async () => {
    await renderChat([[REPORT]]);
    await update({ type: "showTab", tabId: RIGHT_PANEL_SOURCES_TAB });
    await update({ type: "showFiles" });
    await update({ type: "closePanel" });
    act(() => openBrowserInChat("another-session"));
    await flush();
    expect(panel().mode).toBe("closed");

    act(() => openBrowserInChat("session"));

    await flush();
    // Until the stream lists the pages, the browser has one tab
    const browserTab = screen.getByRole("tab", { name: "Browser" });
    expect(browserTab).toHaveAttribute("aria-selected", "true");
    expect(globeOf(browserTab)).toBeInTheDocument();
    expect(screen.getByText("Connecting to the browser")).toBeVisible();
    expect(socket().url).toBe(
      "ws://localhost/api/chat/sessions/session/browser/ws"
    );

    act(() => socket().open());
    receive({ type: "tabs", tabs: [PAGE, DOCS_PAGE], selected: "t1" });
    const strip = screen.getByRole("tablist");
    expect(
      within(strip)
        .getAllByRole("tab")
        .map((tab) => tab.getAttribute("aria-label") ?? tab.textContent)
    ).toEqual(["Sources", "Files", "Example Domain", "docs.example.org"]);
    const example = screen.getByRole("tab", { name: "Example Domain" });
    expect(example).toHaveAttribute("aria-selected", "true");
    for (const name of ["Example Domain", "docs.example.org"])
      expect(globeOf(screen.getByRole("tab", { name }))).toBeInTheDocument();
    expect(panel().activeId).toBe("browser");
    // No second row of tabs inside the browser
    expect(screen.queryByRole("toolbar")).not.toBeInTheDocument();
    expect(socket().sent).toEqual([]);

    // Files hides the browser and keeps its tabs and connection
    act(() => screen.getByRole("tab", { name: "Files" }).click());
    expect(
      screen.getByRole("tab", { name: "docs.example.org" })
    ).toBeInTheDocument();
    expect(viewSockets()).toHaveLength(1);
  });

  test("a browser tab selects its page, and the stream's selection marks the active tab", async () => {
    await renderChat([[REPORT]]);
    await update({ type: "showFiles" });
    act(() => openBrowserInChat("session"));
    await flush();
    act(() => socket().open());
    receive({ type: "tabs", tabs: [PAGE, DOCS_PAGE], selected: "t1" });

    act(() => screen.getByRole("tab", { name: "docs.example.org" }).click());
    expect(socket().sent).toEqual([{ type: "selectTab", tab: "t2" }]);
    receive({ type: "tabs", tabs: [PAGE, DOCS_PAGE], selected: "t2" });
    expect(
      screen.getByRole("tab", { name: "docs.example.org" })
    ).toHaveAttribute("aria-selected", "true");
    expect(socket().sent).toHaveLength(1);
    expect(viewSockets()).toHaveLength(1);

    // From Files, a page's tab shows the browser on that page
    act(() => screen.getByRole("tab", { name: "Files" }).click());
    act(() => screen.getByRole("tab", { name: "Example Domain" }).click());
    expect(socket().sent.at(-1)).toEqual({ type: "selectTab", tab: "t1" });
    expect(panel().activeId).toBe("browser");
    receive({ type: "tabs", tabs: [PAGE, DOCS_PAGE], selected: "t1" });
    expect(screen.getByRole("tab", { name: "Example Domain" })).toHaveAttribute(
      "aria-selected",
      "true"
    );

    // The page closes in the browser; its tab goes with the page list
    receive({ type: "tabs", tabs: [PAGE, DOCS_PAGE], selected: "t2" });
    act(() =>
      screen.getByRole("button", { name: "Close docs.example.org" }).click()
    );
    expect(socket().sent.at(-1)).toEqual({ type: "closeTab", tab: "t2" });
    receive({ type: "tabs", tabs: [PAGE], selected: "t1" });
    expect(
      screen.queryByRole("tab", { name: "docs.example.org" })
    ).not.toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Example Domain" })).toHaveAttribute(
      "aria-selected",
      "true"
    );

    receive({
      type: "tabs",
      tabs: [PAGE, { ...PAGE, id: "t3", title: "Agent page" }],
      selected: "t3",
    });
    expect(screen.getByRole("tab", { name: "Agent page" })).toHaveAttribute(
      "aria-selected",
      "true"
    );
    expect(socket().sent.at(-1)).toEqual({ type: "closeTab", tab: "t2" });

    // The last page closed: the browser closes and the panel goes back to
    // Files
    receive({ type: "tabs", tabs: [], selected: null });
    expect(screen.getByRole("tab", { name: "Files" })).toHaveAttribute(
      "aria-selected",
      "true"
    );
    expect(panel().tabs.includes(RIGHT_PANEL_BROWSER_TAB)).toBe(false);
    expect(socket().readyState).toBe(3);
  });

  test("Files and Sources stay beside the browser in a chat without files, and close with their close buttons", async () => {
    await renderChat([]);
    await update({ type: "showTab", tabId: RIGHT_PANEL_SOURCES_TAB });
    await update({ type: "showFiles" });
    act(() => openBrowserInChat("session"));
    await flush();
    const strip = screen.getByRole("tablist");
    const tabNames = () =>
      within(strip)
        .getAllByRole("tab")
        .map((tab) => tab.getAttribute("aria-label") ?? tab.textContent);
    expect(tabNames()).toEqual(["Sources", "Files", "Browser"]);

    await update({ type: "showFiles" });
    expect(tabNames()).toEqual(["Sources", "Files", "Browser"]);
    expect(screen.getByRole("tab", { name: "Files" })).toHaveAttribute(
      "aria-selected",
      "true"
    );

    act(() => screen.getByRole("button", { name: "Close Files" }).click());
    expect(tabNames()).toEqual(["Sources", "Browser"]);
    act(() => screen.getByRole("button", { name: "Close Sources" }).click());
    expect(tabNames()).toEqual(["Browser"]);
    expect(panel().mode).not.toBe("closed");
  });

  test("every tab opens at the strip's end, Files from the + menu too, and an open tab shows in place", async () => {
    await renderChat([[REPORT]]);
    await update({ type: "showTab", tabId: RIGHT_PANEL_SOURCES_TAB });
    await act(async () => openPublishedFileInChat(REPORT));
    act(() => openBrowserInChat("session"));
    await flush();
    act(() => socket().open());
    receive({ type: "tabs", tabs: [PAGE, DOCS_PAGE], selected: "t1" });
    const tabNames = () =>
      within(screen.getByRole("tablist"))
        .getAllByRole("tab")
        .map((tab) => tab.getAttribute("aria-label") ?? tab.textContent);
    const openFromMenu = async (name: string) => {
      fireEvent.click(screen.getByRole("button", { name: "Open a tab" }));
      fireEvent.click(await screen.findByRole("menuitem", { name }));
    };
    expect(tabNames()).toEqual([
      "Sources",
      "Q3 report",
      "Example Domain",
      "docs.example.org",
    ]);

    await openFromMenu("Files");
    const order = [
      "Sources",
      "Q3 report",
      "Example Domain",
      "docs.example.org",
      "Files",
    ];
    expect(tabNames()).toEqual(order);
    expect(screen.getByRole("tab", { name: "Files" })).toHaveAttribute(
      "aria-selected",
      "true"
    );

    await openFromMenu("Sources");
    expect(tabNames()).toEqual(order);
    expect(screen.getByRole("tab", { name: "Sources" })).toHaveAttribute(
      "aria-selected",
      "true"
    );

    // A page that the browser adds joins the browser's pages
    receive({
      type: "tabs",
      tabs: [PAGE, DOCS_PAGE, { ...PAGE, id: "t3", title: "Agent page" }],
      selected: "t3",
    });
    expect(tabNames()).toEqual([
      "Sources",
      "Q3 report",
      "Example Domain",
      "docs.example.org",
      "Agent page",
      "Files",
    ]);
  });

  test("an incognito chat's + menu offers no browser", async () => {
    setReplies([[REPORT]]);
    render(<Chat replies={[[REPORT]]} incognito />);
    await update({ type: "showTab", tabId: "files" });
    fireEvent.click(screen.getByRole("button", { name: "Open a tab" }));
    expect(
      (await screen.findAllByRole("menuitem")).map((item) => item.textContent)
    ).toEqual(["Files", "Sources"]);
  });

  test("Browser in the + menu opens a new page and shows it", async () => {
    await renderChat([[REPORT]]);
    await update({ type: "showTab", tabId: "files" });
    fireEvent.click(screen.getByRole("button", { name: "Open a tab" }));
    // The + menu opens any panel tab: Files, the browser, and Sources when
    // the chat has sources
    expect(
      (await screen.findAllByRole("menuitem")).map((item) => item.textContent)
    ).toEqual(["Files", "Browser", "Sources"]);
    fireEvent.click(await screen.findByRole("menuitem", { name: "Browser" }));
    await flush();
    // The new page opens once the browser connects
    act(() => socket().open());
    receive({ type: "tabs", tabs: [PAGE], selected: "t1" });
    expect(socket().sent).toEqual([{ type: "newTab" }]);
    const blank = { ...PAGE, id: "t2", url: "about:blank", title: "" };
    receive({ type: "tabs", tabs: [PAGE, blank], selected: "t2" });
    const tabs = within(screen.getByRole("tablist")).getAllByRole("tab");
    expect(tabs.at(-1)).toHaveAccessibleName("Browser");
    expect(tabs.at(-1)).toHaveAttribute("aria-selected", "true");
    expect(panel().activeId).toBe("browser");
    expect(screen.getByText("No page yet")).toBeVisible();

    // On a live browser it opens another page at once
    fireEvent.click(screen.getByRole("button", { name: "Open a tab" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "Browser" }));
    await flush();
    expect(socket().sent.at(-1)).toEqual({ type: "newTab" });
    expect(viewSockets()).toHaveLength(1);
  });

  test("each Browser asked for before the connection opens its own page", async () => {
    await renderChat([[REPORT]]);
    await update({ type: "showTab", tabId: "files" });
    for (let i = 0; i < 2; i++) {
      fireEvent.click(screen.getByRole("button", { name: "Open a tab" }));
      fireEvent.click(await screen.findByRole("menuitem", { name: "Browser" }));
      await flush();
    }
    act(() => socket().open());
    receive({ type: "tabs", tabs: [PAGE], selected: "t1" });
    expect(socket().sent).toEqual([{ type: "newTab" }, { type: "newTab" }]);
  });

  test("a new page asked for before the connection goes only to its own chat's browser", async () => {
    await renderChat([[REPORT]]);
    await update({ type: "showTab", tabId: "files" });
    fireEvent.click(screen.getByRole("button", { name: "Open a tab" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "Browser" }));
    await flush();
    // Closing the browser before it connects drops the new page
    act(() => screen.getByRole("button", { name: "Close Browser" }).click());
    expect(panel().tabs.includes(RIGHT_PANEL_BROWSER_TAB)).toBe(false);
    act(() => openBrowserInChat("session"));
    await flush();
    act(() => socket().open());
    receive({ type: "tabs", tabs: [PAGE], selected: "t1" });
    expect(socket().sent).toEqual([]);
  });

  test("an edited URL does not follow the user to another chat's page of the same id", async () => {
    // Both chats have their browser open
    const store = useChatSessionStore.getState();
    store.createSession("other");
    useChatSessionStore.setState({ currentSessionId: "other" });
    store.updateCurrentRightPanel({ type: "openBrowser" });
    useChatSessionStore.setState({ currentSessionId: "session" });
    await renderChat([[REPORT]]);
    act(() => openBrowserInChat("session"));
    await flush();
    const live = () => {
      socket().open();
      socket().receive({ type: "tabs", tabs: [PAGE], selected: "t1" });
      socket().receive({ type: "control", controller: "you" });
    };
    act(live);
    const address = () => screen.getByRole("textbox", { name: "Address" });
    fireEvent.change(address(), { target: { value: "typed.example" } });
    expect(address()).toHaveValue("typed.example");
    act(() => useChatSessionStore.setState({ currentSessionId: "other" }));
    await flush();
    // The other chat's VM names its first page t1 too
    act(live);
    expect(address()).toHaveValue("https://example.com/");
  });

  test("a download's toast downloads the file from the chat's browser", async () => {
    const toastInfo = jest.spyOn(toast, "info");
    const clicked: HTMLAnchorElement[] = [];
    jest
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(function (this: HTMLAnchorElement) {
        clicked.push(this);
      });
    await renderChat([[REPORT]]);
    act(() => openBrowserInChat("session"));
    await flush();
    act(() => socket().open());
    receive({ type: "tabs", tabs: [PAGE], selected: "t1" });
    receive({ type: "download", fileName: "a b.csv" });
    expect(toastInfo).toHaveBeenCalledTimes(1);
    const [message, options] = toastInfo.mock.calls[0]!;
    expect(message).toBe("The browser downloaded a b.csv");
    expect(options?.action?.label).toBe("Download");
    act(() => options?.action?.onClick());
    expect(clicked).toHaveLength(1);
    expect(clicked[0]!.getAttribute("href")).toBe(
      "/api/chat/sessions/session/browser/downloads/a%20b.csv"
    );
    expect(clicked[0]!.download).toBe("a b.csv");
  });

  test("a browser error shows a translated toast with the service's detail", async () => {
    const toastError = jest.spyOn(toast, "error");
    await renderChat([[REPORT]]);
    act(() => openBrowserInChat("session"));
    await flush();
    act(() => socket().open());
    receive({ type: "tabs", tabs: [PAGE], selected: "t1" });
    receive({ type: "error", message: "net::ERR_NAME_NOT_RESOLVED" });
    expect(toastError).toHaveBeenCalledWith(
      "The browser could not do that. Try again.",
      { description: "net::ERR_NAME_NOT_RESOLVED" }
    );
  });

  test("a download's toast shows and saves its name without bidi controls", async () => {
    const toastInfo = jest.spyOn(toast, "info");
    const clicked: HTMLAnchorElement[] = [];
    jest
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(function (this: HTMLAnchorElement) {
        clicked.push(this);
      });
    await renderChat([[REPORT]]);
    act(() => openBrowserInChat("session"));
    await flush();
    act(() => socket().open());
    receive({ type: "tabs", tabs: [PAGE], selected: "t1" });
    receive({ type: "download", fileName: "invoice\u202Efdp.exe" });
    const [message, options] = toastInfo.mock.calls[0]!;
    expect(message).toBe("The browser downloaded invoicefdp.exe");
    act(() => options?.action?.onClick());
    expect(clicked[0]!.download).toBe("invoicefdp.exe");
    expect(clicked[0]!.getAttribute("href")).toBe(
      "/api/chat/sessions/session/browser/downloads/invoice%E2%80%AEfdp.exe"
    );
  });

  test("a new page asked for before the connection does not go to another chat's browser", async () => {
    await renderChat([[REPORT]]);
    await update({ type: "showTab", tabId: "files" });
    fireEvent.click(screen.getByRole("button", { name: "Open a tab" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "Browser" }));
    await flush();
    act(() => {
      useChatSessionStore.getState().createSession("other");
      useChatSessionStore.setState({ currentSessionId: "other" });
    });
    await update({ type: "openBrowser" });
    await flush();
    act(() => socket().open());
    expect(socket().url).toContain("/sessions/other/");
    receive({ type: "tabs", tabs: [PAGE], selected: "t1" });
    expect(socket().sent).toEqual([]);
  });

  test("a page's close button closes the browser when the connection is down", async () => {
    jest.useFakeTimers();
    try {
      await renderChat([[REPORT]]);
      act(() => openBrowserInChat("session"));
      await flush();
      act(() => socket().open());
      receive({ type: "tabs", tabs: [PAGE, DOCS_PAGE], selected: "t1" });
      act(() => {
        socket().readyState = 3;
        socket().dispatchEvent(
          Object.assign(new Event("close"), { code: 1006 })
        );
      });
      act(() =>
        screen.getByRole("button", { name: "Close docs.example.org" }).click()
      );
      expect(panel().tabs.includes(RIGHT_PANEL_BROWSER_TAB)).toBe(false);
      expect(
        screen.queryByRole("tab", { name: "Example Domain" })
      ).not.toBeInTheDocument();
    } finally {
      jest.useRealTimers();
    }
  });

  test("the focus on the tab that stands for the browser goes to the page's tab", async () => {
    await renderChat([[REPORT]]);
    act(() => openBrowserInChat("session"));
    await flush();
    const browserTab = screen.getByRole("tab", { name: "Browser" });
    act(() => browserTab.focus());
    act(() => socket().open());
    receive({ type: "tabs", tabs: [PAGE], selected: "t1" });
    expect(screen.getByRole("tab", { name: "Example Domain" })).toHaveFocus();
  });
  test("only a page in a frame sends a one-use token, the cookie's stand-in", async () => {
    jest.mocked(fetchWebSocketToken).mockClear();
    await renderChat([[REPORT]]);
    act(() => openBrowserInChat("session"));
    await flush();
    expect(socket().url).toBe(
      "ws://localhost/api/chat/sessions/session/browser/ws"
    );
    expect(fetchWebSocketToken).not.toHaveBeenCalled();

    jest.mocked(pageIsFramed).mockReturnValue(true);
    act(() =>
      socket().dispatchEvent(Object.assign(new Event("close"), { code: 1006 }))
    );
    // The reconnect after the drop asks for a token
    await waitFor(() =>
      expect(socket().url).toBe(
        "ws://localhost/api/chat/sessions/session/browser/ws?token=token"
      )
    );
    expect(fetchWebSocketToken).toHaveBeenCalledTimes(1);
    jest.mocked(pageIsFramed).mockReturnValue(false);
  });

  describe("a panel that opens on a chat with a closed browser", () => {
    const resumeSocket = () => {
      const last = FakeSocket.instances
        .filter((ws) => ws.url.includes("resume=true"))
        .at(-1);
      if (!last) throw new Error("The panel made no resume check");
      return last;
    };
    const AGENT_PAGE = { ...PAGE, controller: "agent" };
    const agentOf = (tab: HTMLElement) =>
      tab
        .closest<HTMLElement>('[role="presentation"]')
        ?.querySelector('[data-testid="agent-icon"]');

    test("shows the agent's pages of the running browser, marked as the agent's", async () => {
      await renderChat([[REPORT]]);
      await update({ type: "showFiles" });
      await flush();
      expect(resumeSocket().url).toBe(
        "ws://localhost/api/chat/sessions/session/browser/ws?resume=true"
      );
      expect(viewSockets()).toHaveLength(0);
      act(() =>
        resumeSocket().receive({
          type: "tabs",
          tabs: [AGENT_PAGE, DOCS_PAGE],
          selected: "t1",
        })
      );
      await flush();
      expect(resumeSocket().readyState).toBe(3);
      expect(panel().tabs.includes(RIGHT_PANEL_BROWSER_TAB)).toBe(true);
      expect(panel().activeId).toBe("browser");
      act(() => socket().open());
      receive({
        type: "tabs",
        tabs: [AGENT_PAGE, DOCS_PAGE],
        selected: "t1",
      });
      const agentTab = screen.getByRole("tab", { name: "Example Domain" });
      expect(agentTab).toHaveAttribute("aria-selected", "true");
      expect(agentOf(agentTab)).toBeInTheDocument();
      expect(globeOf(agentTab)).toBeNull();
      const userTab = screen.getByRole("tab", { name: "docs.example.org" });
      expect(globeOf(userTab)).toBeInTheDocument();
      expect(agentOf(userTab)).toBeNull();
    });

    test("adds no browser when the browser does not run or has no pages", async () => {
      await renderChat([[REPORT]]);
      await update({ type: "showFiles" });
      await flush();
      act(() =>
        resumeSocket().dispatchEvent(
          Object.assign(new Event("close"), { code: 4404 })
        )
      );
      await flush();
      expect(panel().tabs.includes(RIGHT_PANEL_BROWSER_TAB)).toBe(false);

      await update({ type: "closePanel" });
      await update({ type: "showFiles" });
      await flush();
      act(() =>
        resumeSocket().receive({ type: "tabs", tabs: [], selected: null })
      );
      await flush();
      expect(panel().tabs.includes(RIGHT_PANEL_BROWSER_TAB)).toBe(false);
      expect(viewSockets()).toHaveLength(0);
    });

    test("a panel already open, as after a reload, keeps its tab while the browser joins", async () => {
      await update({ type: "showFiles" });
      await renderChat([[REPORT]]);
      await flush();
      act(() =>
        resumeSocket().receive({ type: "tabs", tabs: [PAGE], selected: "t1" })
      );
      await flush();
      expect(panel().tabs.includes(RIGHT_PANEL_BROWSER_TAB)).toBe(true);
      expect(panel().activeId).toBe(RIGHT_PANEL_FILES_TAB);
    });

    test("keeps the tab that the user moved to during the check", async () => {
      await renderChat([[REPORT]]);
      await update({ type: "showFiles" });
      await flush();
      expect(panel().activeId).toBe("files");
      expect(resumeSocket().readyState).toBe(0);
      await update({ type: "showTab", tabId: RIGHT_PANEL_SOURCES_TAB });
      act(() =>
        resumeSocket().receive({ type: "tabs", tabs: [PAGE], selected: "t1" })
      );
      await flush();
      expect(panel().tabs.includes(RIGHT_PANEL_BROWSER_TAB)).toBe(true);
      expect(panel().activeId).toBe(RIGHT_PANEL_SOURCES_TAB);
    });
  });
});

/** Shows a reply that waits for approval of each of `tools`. */
function showApprovals(tools: string[]) {
  const user: Message = {
    nodeId: 1,
    messageId: 1,
    type: "user",
    message: "Look it up",
    files: [],
    packets: [],
    toolCall: null,
    parentNodeId: null,
    latestChildNodeId: 2,
    childrenNodeIds: [2],
  };
  const reply: Message = {
    nodeId: 2,
    messageId: 2,
    type: "assistant",
    message: "",
    files: [],
    packets: tools.map((tool) => ({
      placement: { turn_index: 1, tab_index: 0 },
      obj: {
        type: PacketType.TOOL_APPROVAL_REQUEST,
        approval_id: tool,
        tool_call_id: `call-${tool}`,
        tool_name: tool,
        display_name: tool,
        arguments: {},
        agent_name: null,
      },
    })),
    toolCall: null,
    parentNodeId: 1,
  };
  useChatSessionStore.getState().updateSessionMessageTree(
    "session",
    new Map([
      [1, user],
      [2, reply],
    ])
  );
}

describe("the user's Chrome", () => {
  const originalWebSocket = globalThis.WebSocket;
  // Whether the chat uses the user's Chrome, whether its switch is on
  // without a connected Chrome, and whether it is on with a connected Chrome
  // but no grant yet
  let shared = false;
  let switchOnly = false;
  let switchConnected = false;

  beforeEach(() => {
    mockChromeAvailable = true;
    shared = false;
    switchOnly = false;
    switchConnected = false;
    FakeSocket.instances = [];
    Object.defineProperty(globalThis, "WebSocket", {
      configurable: true,
      writable: true,
      value: FakeSocket,
    });
    jest.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
    jest.spyOn(globalThis, "fetch").mockImplementation(async () => {
      const grant = shared
        ? {
            tabs: [{ id: "1", url: "https://wiki.example/", title: "Wiki" }],
            current: "1",
            expires_at: Date.now() / 1000 + 600,
          }
        : null;
      // The jsdom fetch polyfill has no `Response.json`
      return new Response(
        JSON.stringify({
          installations: switchOnly ? [] : [{ installation_id: "i1" }],
          grant,
          use_chrome: shared || switchOnly || switchConnected,
        }),
        { headers: { "Content-Type": "application/json" } }
      );
    });
  });
  afterEach(() => {
    mockChromeAvailable = false;
    Object.defineProperty(globalThis, "WebSocket", {
      configurable: true,
      writable: true,
      value: originalWebSocket,
    });
  });

  const sandboxSockets = () =>
    FakeSocket.instances.filter((socket) => socket.url.endsWith("/browser/ws"));

  test("while the chat uses Chrome, the agent's browser opens no sandbox browser, and the + menu offers none", async () => {
    shared = true;
    await renderChat([[REPORT]]);
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());

    act(() => openBrowserInChat("session"));
    await waitFor(() =>
      expect(panel().tabs.includes(RIGHT_PANEL_BROWSER_TAB)).toBe(false)
    );
    expect(sandboxSockets()).toHaveLength(0);
    await update({ type: "showTab", tabId: "files" });
    fireEvent.click(screen.getByRole("button", { name: "Open a tab" }));
    expect(
      (await screen.findAllByRole("menuitem")).map((item) => item.textContent)
    ).toEqual(["Files", "Sources"]);
  });

  test("a turn that binds Chrome before the panel's next fetch opens no sandbox browser", async () => {
    await renderChat([[REPORT]]);
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
    // The panel's last fetch still says the chat does not use Chrome
    shared = true;
    act(() => openBrowserInChat("session"));
    await waitFor(() =>
      expect(panel().tabs.includes(RIGHT_PANEL_BROWSER_TAB)).toBe(false)
    );
  });

  test("a send that the server has not accepted does not decide its turn's browser", async () => {
    await renderChat([[REPORT]]);
    act(() => openBrowserInChat("session"));
    await screen.findByRole("tab", { name: "Browser" });
    // The next send: the panel reads Chrome before the server binds it
    const reads = jest.mocked(globalThis.fetch).mock.calls.length;
    act(() =>
      useChatSessionStore.getState().updateChatState("session", "loading")
    );
    await waitFor(() =>
      expect(jest.mocked(globalThis.fetch).mock.calls.length).toBeGreaterThan(
        reads
      )
    );
    await act(async () => {});
    // The server accepts the turn with Chrome bound
    shared = true;
    act(() =>
      useChatSessionStore.getState().updateChatState("session", "streaming")
    );
    await waitFor(() =>
      expect(panel().tabs.includes(RIGHT_PANEL_BROWSER_TAB)).toBe(false)
    );
  });

  test("a sandbox browser that was open before Chrome stays open until the next turn", async () => {
    await renderChat([[REPORT]]);
    act(() => openBrowserInChat("session"));
    await screen.findByRole("tab", { name: "Browser" });
    shared = true;
    expect(panel().tabs.includes(RIGHT_PANEL_BROWSER_TAB)).toBe(true);

    act(() =>
      useChatSessionStore.getState().updateChatState("session", "loading")
    );
    await waitFor(() =>
      expect(panel().tabs.includes(RIGHT_PANEL_BROWSER_TAB)).toBe(false)
    );
  });

  test("a queued turn that starts while the chat streams leaves the earlier turn's sandbox browser", async () => {
    await renderChat([[REPORT]]);
    act(() => openBrowserInChat("session"));
    await screen.findByRole("tab", { name: "Browser" });
    shared = true;
    // The next turn's user message arrives; the chat state stays streaming
    act(() => {
      const tree = new Map(
        useChatSessionStore.getState().sessions.get("session")?.messageTree
      );
      const reply = tree.get(1);
      if (reply)
        tree.set(1, { ...reply, latestChildNodeId: 3, childrenNodeIds: [3] });
      tree.set(3, {
        nodeId: 3,
        messageId: 3,
        type: "user",
        message: "Next",
        files: [],
        packets: [],
        toolCall: null,
        parentNodeId: 1,
      });
      useChatSessionStore.getState().updateSessionMessageTree("session", tree);
    });
    await waitFor(() =>
      expect(panel().tabs.includes(RIGHT_PANEL_BROWSER_TAB)).toBe(false)
    );
  });

  test("a switch turned on mid-turn with a connected Chrome keeps the turn's sandbox browser", async () => {
    // The switch is on and Chrome is connected, but no turn bound it yet
    switchConnected = true;
    await renderChat([[REPORT]]);
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
    await act(async () => {});
    act(() => openBrowserInChat("session"));
    await screen.findByRole("tab", { name: "Browser" });
    await act(async () => {});
    expect(panel().tabs.includes(RIGHT_PANEL_BROWSER_TAB)).toBe(true);
  });

  test("a switch on without a connected Chrome offers no sandbox browser either", async () => {
    switchOnly = true;
    await renderChat([[REPORT]]);
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
    await update({ type: "showTab", tabId: "files" });
    fireEvent.click(screen.getByRole("button", { name: "Open a tab" }));
    expect(
      (await screen.findAllByRole("menuitem")).map((item) => item.textContent)
    ).toEqual(["Files", "Sources"]);
  });
});

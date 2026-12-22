import { useMemo, useRef, useState, type ReactNode } from "react";
import { act, render, screen, within } from "@tests/setup/test-utils";
import {
  type Packet,
  PacketType,
  StopReason,
  type PublishedFile,
} from "@/app/app/services/streamingModels";
import {
  ChatSessionSharedStatus,
  type BackendChatSession,
  type BackendMessage,
} from "@/app/app/types";
import type { Agent } from "@/lib/agents/types";
import { ValidSources } from "@/lib/connectors/types/source";
import type { OnyxDocument } from "@/lib/search/types";
import { fetchChatFile } from "@/lib/chat/svc";
import { resumeStream } from "@/app/app/services/lib";
import SharedAppPage from "@/views/SharedAppPage";
import { useOpenedSharedChats } from "@/lib/chat/sharedChat";
import { AppWorkspaceElementsContext } from "@/layouts/chromes/AppWorkspace";
import { RootLayoutRightPanelSlotContext } from "@opal/layouts";

jest.mock("@/lib/chat/svc", () => ({
  ...jest.requireActual("@/lib/chat/svc"),
  fetchChatFile: jest.fn(),
}));
jest.mock("@/app/app/services/lib", () => ({
  ...jest.requireActual("@/app/app/services/lib"),
  resumeStream: jest.fn(),
}));
jest.mock("@/lib/languageModels/hooks", () => ({
  useLanguageModels: () => ({ llmProviders: [] }),
}));
// ReadOnlyComposer.test.tsx covers the locked composer itself.
jest.mock("@/sections/input/ReadOnlyComposer", () => ({
  __esModule: true,
  default: ({
    agent,
    modelName,
    children,
  }: {
    agent: Agent;
    modelName: string | null;
    children: React.ReactNode;
  }) => (
    <div
      data-testid="read-only-composer"
      data-agent-id={agent.id}
      data-model-name={modelName ?? ""}
    >
      {children}
    </div>
  ),
}));
jest.mock("@/providers/AppBackgroundProvider", () => ({
  useAppBackground: () => ({ hasBackground: false }),
}));
jest.mock("@/lib/navigation/hooks", () => ({
  useAppPosition: () => ({
    linkToNewSession: () => ({}),
    isSharedChat: () => true,
    sharedChat: () => null,
  }),
}));
jest.mock("@/providers/VoiceModeProvider", () => ({
  useVoiceMode: () => ({
    resetTTS: jest.fn(),
    streamTTS: jest.fn(),
    stopTTS: jest.fn(),
    revealedCharCount: 0,
    autoPlayback: false,
    isAudioSyncActive: false,
    activeMessageNodeId: null,
    isAwaitingAutoPlaybackStart: false,
  }),
}));
jest.mock("@/hooks/useVoiceStatus", () => ({
  useVoiceStatus: () => ({
    sttEnabled: false,
    ttsEnabled: false,
    isLoading: false,
    error: undefined,
  }),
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

function message(
  id: number,
  type: "user" | "assistant",
  parent: number | null,
  child: number | null
): BackendMessage {
  return {
    message_id: id,
    message_type: type,
    parent_message: parent,
    latest_child_message: child,
    message: "",
    files: [],
    time_sent: new Date().toISOString(),
    citations: null,
    context_docs: null,
    tool_call: null,
  } as unknown as BackendMessage;
}

function sharedChat(
  publishedFiles: PublishedFile[] = [REPORT]
): BackendChatSession {
  return {
    chat_session_id: "shared",
    description: "Shared chat",
    persona_id: 0,
    persona_name: "Assistant",
    messages: [message(1, "user", null, 2), message(2, "assistant", 1, null)],
    time_created: new Date().toISOString(),
    time_updated: new Date().toISOString(),
    shared_status: ChatSessionSharedStatus.Public,
    current_temperature_override: null,
    current_reasoning_effort_override: null,
    current_long_context: false,
    owner_name: null,
    packets: [
      [
        {
          placement: { turn_index: 0, tab_index: 0 },
          obj: {
            type: PacketType.PUBLISH_FILES_END,
            files: [REPORT],
            error: null,
          },
        },
        {
          placement: { turn_index: 0, tab_index: 0 },
          obj: { type: PacketType.STOP, stop_reason: StopReason.FINISHED },
        },
      ],
    ],
    published_files: publishedFiles,
  };
}

// A chat whose answer cites a chat file without a link
function citedChat(): BackendChatSession {
  // A citation's ID carries the chat file after its source prefix
  const cited: OnyxDocument = {
    document_id: "FILE_CONNECTOR__file-doc",
    semantic_identifier: "notes.md",
    link: "",
    source_type: ValidSources.File,
    blurb: "",
    boost: 0,
    hidden: false,
    score: 1,
    chunk_ind: 0,
    match_highlights: [],
    metadata: {},
    updated_at: null,
    is_internet: false,
  };
  const placement = { turn_index: 0, tab_index: 0 };
  const chat = sharedChat();
  return {
    ...chat,
    messages: [
      chat.messages[0]!,
      {
        ...chat.messages[1]!,
        context_docs: [cited],
        citations: { 1: cited.document_id },
      },
    ],
    packets: [
      [
        {
          placement,
          obj: {
            type: PacketType.MESSAGE_START,
            id: "answer",
            content: "Revenue grew [[1]](https://onyx.app).",
            final_documents: [cited],
          },
        },
        {
          placement,
          obj: {
            type: PacketType.CITATION_INFO,
            citation_number: 1,
            document_id: cited.document_id,
          },
        },
        { placement, obj: { type: PacketType.SECTION_END } },
        {
          placement,
          obj: { type: PacketType.STOP, stop_reason: StopReason.FINISHED },
        },
      ],
    ],
  };
}

// The shared chat in the app chrome's workspace, which the panel needs
function SharedChatInWorkspace({ children }: { children: ReactNode }) {
  const workspace = useRef<HTMLDivElement>(null);
  const page = useRef<HTMLDivElement>(null);
  const [panelToggleSlot, setPanelToggleSlot] = useState<HTMLElement | null>(
    null
  );
  const [headerTitleSlot, setHeaderTitleSlot] = useState<HTMLElement | null>(
    null
  );
  const elements = useMemo(
    () => ({
      workspace,
      page,
      panelToggleSlot,
      headerTitleSlot,
    }),
    [panelToggleSlot, headerTitleSlot]
  );
  // As the app chrome does, the right panel renders outside the page, which
  // stays the same element
  const [rightPanel, setRightPanel] = useState<ReactNode>(null);
  return (
    <RootLayoutRightPanelSlotContext.Provider value={setRightPanel}>
      <AppWorkspaceElementsContext.Provider value={elements}>
        <header ref={setHeaderTitleSlot} />
        <div ref={workspace}>
          <div ref={setPanelToggleSlot} />
          {children}
        </div>
        {rightPanel}
      </AppWorkspaceElementsContext.Provider>
    </RootLayoutRightPanelSlotContext.Provider>
  );
}

function renderSharedChat(chatSession: BackendChatSession) {
  return render(
    <SharedChatInWorkspace>
      <SharedAppPage chatSession={chatSession} persona={{ id: 7 } as Agent} />
    </SharedChatInWorkspace>
  );
}

const panelToggle = () => screen.getByRole("button", { name: "Toggle panel" });

beforeAll(() => {
  // The chat scroller scrolls its element, which jsdom does not implement
  Element.prototype.scrollTo = jest.fn();
  Object.defineProperty(window.URL, "createObjectURL", {
    configurable: true,
    value: () => "blob:report",
  });
  Object.defineProperty(window.URL, "revokeObjectURL", {
    configurable: true,
    value: () => undefined,
  });
});

test("a shared chat's card opens its file in the Files panel, read-only", async () => {
  jest.mocked(fetchChatFile).mockResolvedValue(
    new Response("Revenue grew.", {
      headers: { "Content-Type": "text/markdown" },
    })
  );
  renderSharedChat(sharedChat());

  await screen.findByRole("button", { name: "Preview report.md" });
  expect(panelToggle()).toHaveAttribute("aria-expanded", "false");

  await act(async () => {
    screen.getByRole("button", { name: "Preview report.md" }).click();
  });
  expect(
    await screen.findByRole("region", { name: "Preview of Q3 report" })
  ).toBeVisible();
  expect(panelToggle()).toHaveAttribute("aria-expanded", "true");
  // No Sources tab: a shared chat shows only its files
  expect(screen.queryByRole("tab", { name: "Sources" })).toBeNull();

  act(() => panelToggle().click());
  expect(panelToggle()).toHaveAttribute("aria-expanded", "false");
});

test("a shared chat's card opens its file when the chat lists no files", async () => {
  jest.mocked(fetchChatFile).mockResolvedValue(
    new Response("Revenue grew.", {
      headers: { "Content-Type": "text/markdown" },
    })
  );
  renderSharedChat(sharedChat([]));
  await screen.findByRole("button", { name: "Preview report.md" });
  expect(panelToggle()).toBeVisible();

  await act(async () => {
    screen.getByRole("button", { name: "Preview report.md" }).click();
  });
  expect(
    await screen.findByRole("region", { name: "Preview of Q3 report" })
  ).toBeVisible();
});

test("a shared chat's card of an older version opens that version, labelled", async () => {
  jest.mocked(fetchChatFile).mockResolvedValue(
    new Response("Revenue grew.", {
      headers: { "Content-Type": "text/markdown" },
    })
  );
  // A background subagent published a newer version, which only the list
  // holds
  renderSharedChat(
    sharedChat([
      { ...REPORT, file_id: "file-2", title: "Q4 report", version: 2 },
    ])
  );

  await act(async () => {
    screen.getByRole("button", { name: "Preview report.md" }).click();
  });
  expect(
    await screen.findByRole("region", { name: "Preview of Q3 report" })
  ).toBeVisible();
  expect(fetchChatFile).toHaveBeenLastCalledWith(
    "file-1",
    "original",
    expect.any(AbortSignal)
  );
  expect(
    screen.getByRole("tab", { name: "Q3 report (v1 of 2)" })
  ).toBeVisible();
});

test("a shared chat's reload reads the shared chat's latest page for a newer list", async () => {
  renderSharedChat(sharedChat());
  await screen.findByRole("button", { name: "Preview report.md" });
  act(() => panelToggle().click());
  expect(screen.queryByRole("button", { name: "Open Chart" })).toBeNull();

  const chart: PublishedFile = {
    ...REPORT,
    file_id: "file-2",
    name: "chart.md",
    title: "Chart",
    path: "/home/onyx/chart.md",
    display_path: "chart.md",
    artifact_id: "artifact-chart",
  };
  const fetchPage = jest
    .spyOn(global, "fetch")
    .mockResolvedValue(
      new Response(JSON.stringify(sharedChat([chart, REPORT])))
    );
  await act(async () =>
    screen.getByRole("button", { name: "Refresh files" }).click()
  );
  expect(fetchPage).toHaveBeenCalledWith(
    expect.stringMatching(
      /^\/api\/chat\/get-chat-session\/shared\?.*is_shared=true/
    ),
    expect.objectContaining({ cache: "no-store" })
  );
  expect(screen.getByRole("button", { name: "Open Chart" })).toBeVisible();
  fetchPage.mockRestore();
});

test("a shared chat's citation of a file without a link opens its preview in the panel, not a dialog", async () => {
  jest.mocked(fetchChatFile).mockResolvedValue(
    new Response("Revenue grew.", {
      headers: { "Content-Type": "text/markdown" },
    })
  );
  renderSharedChat(citedChat());

  const citation = await screen.findByRole("button", {
    name: "notes.md",
  });
  expect(panelToggle()).toHaveAttribute("aria-expanded", "false");
  await act(async () => citation.click());

  expect(screen.getByRole("tab", { name: "notes.md" })).toHaveAttribute(
    "aria-selected",
    "true"
  );
  expect(
    await screen.findByRole("region", { name: "Preview of notes.md" })
  ).toBeVisible();
  expect(fetchChatFile).toHaveBeenLastCalledWith(
    "file-doc",
    "original",
    expect.any(AbortSignal)
  );
  expect(panelToggle()).toHaveAttribute("aria-expanded", "true");
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("an opened shared chat is listed once for the sidebar", async () => {
  useOpenedSharedChats.setState({ chats: [] });
  const first = renderSharedChat(sharedChat());
  await screen.findByRole("button", { name: "Start New Session" });
  first.unmount();
  renderSharedChat(sharedChat());
  await screen.findByRole("button", { name: "Start New Session" });

  expect(useOpenedSharedChats.getState().chats).toEqual([
    expect.objectContaining({
      id: "shared",
      title: "Shared chat",
      unread: false,
    }),
  ]);
});

test("a shared chat's title sits in the page header after Shared", async () => {
  renderSharedChat({ ...sharedChat(), owner_name: "Ada" });

  const header = await screen.findByRole("banner");
  expect(await within(header).findByText("Shared")).toBeVisible();
  expect(within(header).getByText("/")).toBeVisible();
  expect(within(header).getByText("Shared chat")).toBeVisible();
  // One sentence, after the title
  expect(within(header).getByText(/^Shared on .+ by Ada$/)).toBeVisible();
});

test("a shared chat's input bar is locked and offers a new session", async () => {
  const chat = sharedChat();
  renderSharedChat({
    ...chat,
    current_alternate_model: "model-1",
    messages: chat.messages.map((m) =>
      m.message_type === "assistant"
        ? { ...m, model_display_name: "model-2" }
        : m
    ),
  });

  expect(
    await screen.findByRole("button", { name: "Start New Session" })
  ).toBeEnabled();
  // The chat's own composer, locked, for the shared chat's agent and model
  const composer = screen.getByTestId("read-only-composer");
  expect(composer).toHaveAttribute("data-agent-id", "7");
  expect(composer).toHaveAttribute("data-model-name", "model-2");
});

test("every message of a shared chat shows its time, and no feedback", async () => {
  const chat = sharedChat();
  renderSharedChat({
    ...chat,
    messages: chat.messages.map((m) => ({
      ...m,
      time_sent: `2026-12-10T0${m.message_id}:00:00Z`,
    })),
  });

  await screen.findByRole("button", { name: "Preview report.md" });
  const times = screen
    .getAllByTestId("message-time")
    .map((time) => time.querySelector("time")?.getAttribute("dateTime"));
  expect(times).toEqual([
    expect.stringContaining("2026-12-10T01:00"),
    expect.stringContaining("2026-12-10T02:00"),
  ]);
  expect(screen.queryByRole("button", { name: "Good Response" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Bad Response" })).toBeNull();
});

test("a shared chat's Sources button opens the answer's sources in the panel", async () => {
  renderSharedChat(citedChat());

  const sources = await screen.findByRole("button", { name: "Sources" });
  expect(sources).toHaveAttribute("aria-expanded", "false");
  await act(async () => sources.click());

  expect(sources).toHaveAttribute("aria-expanded", "true");
  expect(panelToggle()).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByRole("tab", { name: "Sources" })).toHaveAttribute(
    "aria-selected",
    "true"
  );
  const panel = screen.getByRole("tabpanel");
  expect(
    within(panel).getByRole("button", { name: /notes\.md/ })
  ).toBeVisible();

  await act(async () => sources.click());
  expect(sources).toHaveAttribute("aria-expanded", "false");
});

test("a shared chat follows its owner's running answer, then shows the saved answer", async () => {
  const placement = { turn_index: 0, tab_index: 0 };
  const chat = sharedChat([]);
  const answer = (content: string): Packet[] => [
    {
      placement,
      obj: {
        type: PacketType.MESSAGE_START,
        id: "answer",
        content,
        final_documents: null,
      },
    },
    { placement, obj: { type: PacketType.SECTION_END } },
    {
      placement,
      obj: { type: PacketType.STOP, stop_reason: StopReason.FINISHED },
    },
  ];
  // While the answer runs, its saved row is a placeholder with a stop
  const running: BackendChatSession = {
    ...chat,
    messages: [
      chat.messages[0]!,
      {
        ...chat.messages[1]!,
        message:
          "Response was terminated prior to completion, try regenerating.",
      },
    ],
    packets: [
      [
        {
          placement,
          obj: { type: PacketType.STOP, stop_reason: StopReason.FINISHED },
        },
      ],
    ],
    is_processing: true,
    current_stream: { stream_id: 7, response_ids: [2] },
  };
  let endStream: () => void = () => {};
  const streamEnded = new Promise<void>((resolve) => {
    endStream = resolve;
  });
  jest.mocked(resumeStream).mockImplementation(async function* () {
    yield { stream_id: 7, next_cursor: 0, replay_complete: false };
    yield {
      placement,
      obj: {
        type: PacketType.MESSAGE_START,
        id: "answer",
        content: "Hello, my name is Onyx.",
        final_documents: null,
      },
    };
    yield { stream_id: 7, next_cursor: 1, replay_complete: true };
    await streamEnded;
    yield {
      placement,
      obj: { type: PacketType.STOP, stop_reason: StopReason.FINISHED },
    };
    yield { stream_id: 7, next_cursor: 2, replay_complete: true };
  });
  const saved: BackendChatSession = {
    ...chat,
    packets: [answer("Hello, my name is Onyx. The answer is saved.")],
    is_processing: false,
    current_stream: null,
  };
  const fetchPage = jest
    .spyOn(global, "fetch")
    .mockResolvedValue(new Response(JSON.stringify(saved)));

  renderSharedChat(running);

  expect(await screen.findByText("Hello, my name is Onyx.")).toBeVisible();
  expect(resumeStream).toHaveBeenCalledWith(
    "shared",
    7,
    0,
    expect.any(AbortSignal),
    { shared: true }
  );
  expect(fetchPage).not.toHaveBeenCalled();

  await act(async () => endStream());
  expect(
    await screen.findByText("Hello, my name is Onyx. The answer is saved.")
  ).toBeVisible();
  expect(fetchPage).toHaveBeenCalledWith(
    expect.stringMatching(
      /^\/api\/chat\/get-chat-session\/shared\?.*is_shared=true/
    ),
    expect.objectContaining({ cache: "no-store" })
  );
  fetchPage.mockRestore();
});

test("a shared chat opens at the end of the messages after the loader", () => {
  const height = jest
    .spyOn(Element.prototype, "scrollHeight", "get")
    .mockImplementation(function (this: Element) {
      return this.querySelector('[id^="message-"]') ? 1000 : 0;
    });
  jest.mocked(Element.prototype.scrollTo).mockClear();
  try {
    renderSharedChat(sharedChat());
    expect(Element.prototype.scrollTo).toHaveBeenCalledWith({
      top: 1000,
      behavior: "instant",
    });
  } finally {
    height.mockRestore();
  }
});

import { PublishedFilesPanelContext } from "@/lib/chat/filesPanel";
import {
  deferred,
  fireEvent,
  render,
  renderHook,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { SWRConfig } from "swr";
import { act, createRef } from "react";
import AppInputBar, {
  type AppInputBarHandle,
  type AppInputBarProps,
} from "@/sections/input/AppInputBar";
import { type ProjectFile, UserFileStatus } from "@/lib/projects/types";
import { ChatFileType } from "@/app/app/types";
import { useLlmManager } from "@/lib/hooks";
import { useToolConfiguration } from "@/lib/tools/hooks";
import { useChatSessionQueue } from "@/lib/chat/hooks";
import type { MinimalAgent } from "@/lib/agents/types";
import { Button } from "@opal/components";
import type { ToolSnapshot } from "@/lib/tools/types";
import type { ChatState, Message } from "@/app/app/types";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { SYSTEM_NODE_ID } from "@/app/app/services/messageTree";
import type { LibraryChild } from "@/lib/library/types";
import type { PickerSections } from "@/lib/skills/picker";
import { useChatSkills } from "@/lib/skills/hooks";
import type { ChatSkill } from "@/lib/skills/types";
import type { MemberIntegration } from "@/lib/integrations/types";
import { makeMemberIntegration } from "@tests/setup/memberIntegrationTestUtils";
import { draftKey } from "@/hooks/useDraft";
import { releaseUploads, trackUpload } from "@/lib/upload/progress";
import type MicrophoneButton from "@/sections/input/MicrophoneButton";
import {
  MAX_MENTIONS_PER_MESSAGE,
  type ChatSessionQueue,
  type ComposedMessage,
  type PendingChatMessage,
} from "@/lib/chat/types";
import type { SalesHandoff } from "@/lib/playground-sales/types";
import {
  ASK_ADMIN_HANDOFF,
  NO_HANDOFF,
  panelHandoff,
} from "@tests/setup/salesHandoffTestUtils";

function memberTool(overrides: Partial<ToolSnapshot> = {}): ToolSnapshot {
  return {
    id: 7,
    name: "Reports API",
    display_name: "Reports API",
    description: "Read weekly reports and project summaries.",
    definition: {},
    custom_headers: [],
    in_code_tool_id: null,
    passthrough_auth: false,
    enabled: true,
    chat_selectable: true,
    agent_creation_selectable: true,
    default_enabled: false,
    permissions: {},
    ...overrides,
  };
}

const storedMcpTool = memberTool({
  id: 71,
  name: "search_issues",
  display_name: "Search issues",
  description: "Find issues in the projects you can access.",
  definition: null,
  mcp_server_id: 7,
});

jest.mock("@/lib/hooks", () => ({
  useLlmManager: () => ({
    isLoadingProviders: true,
    currentLlm: { name: "OpenAI", modelName: "gpt" },
  }),
}));
let mockUser: {
  id: string;
  preferences: object;
  is_anonymous_user?: boolean;
} | null = null;
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({
    user: mockUser,
    isAdmin: false,
    permissions: [],
    adminCapabilities: [],
  }),
}));
const NO_SKILLS: PickerSections = { skills: [], integrations: [] };
let mockChatSkills: PickerSections | null = NO_SKILLS;
let mockIntegrations: MemberIntegration[] = [];
jest.mock("@/lib/skills/hooks", () => {
  const actual =
    jest.requireActual<typeof import("@/lib/skills/hooks")>(
      "@/lib/skills/hooks"
    );
  return {
    ...actual,
    useChatSkills: (options: { builtIns: boolean }) =>
      mockChatSkills === null
        ? actual.useChatSkills(options)
        : { entries: mockChatSkills, onInputFocus: () => undefined },
  };
});
let mockLibraryItems: LibraryChild[] = [];
// The entries keep their identity while the items do, as SWR data does.
const mockLibraryEntries = new Map<LibraryChild[] | null, PickerSections>();
jest.mock("@/lib/library/hooks", () => ({
  ...jest.requireActual("@/lib/library/hooks"),
  // An attached item's chip shows the name it was attached with.
  usePublishedLibraryFile: () => ({ data: undefined }),
  useLibraryFolder: () => ({ data: undefined }),
  useLibraryPickerEntries: (query: string | null) => {
    const items = query === null ? null : mockLibraryItems;
    if (!mockLibraryEntries.has(items))
      mockLibraryEntries.set(items, {
        skills: [],
        integrations: [],
        library: (items ?? []).map((item) => ({ kind: "library", item })),
      });
    return mockLibraryEntries.get(items);
  },
}));
let mockIncognitoEnabled = false;
jest.mock("@/providers/IncognitoProvider", () => ({
  useIncognito: () => ({ incognitoEnabled: mockIncognitoEnabled }),
}));
let mockSearchResults = false;
jest.mock("@/providers/QueryControllerProvider", () => ({
  useQueryController: () => ({
    state: {
      phase: mockSearchResults ? "search-results" : "idle",
      appMode: "chat",
    },
  }),
}));
jest.mock("@/providers/VoiceModeProvider", () => ({
  useVoiceMode: () => ({ stopTTS: jest.fn() }),
}));
let mockSttEnabled = false;
jest.mock("@/hooks/useVoiceStatus", () => ({
  useVoiceStatus: () => ({ sttEnabled: mockSttEnabled }),
}));
let mockMicrophone: React.ComponentProps<typeof MicrophoneButton> | null = null;
jest.mock("@/sections/input/MicrophoneButton", () => ({
  __esModule: true,
  default: (props: React.ComponentProps<typeof MicrophoneButton>) => {
    mockMicrophone = props;
    return null;
  },
}));
let mockSettings: Record<string, unknown> = { appName: "Onyx" };
jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => mockSettings,
}));
let mockHandoff: SalesHandoff = NO_HANDOFF;
jest.mock("@/lib/playground-sales/hooks", () => ({
  useSalesHandoff: () => mockHandoff,
}));
jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
}));
let mockChatId: string | null = null;
jest.mock("@/lib/navigation/hooks", () => ({
  useAppPosition: () => ({
    isNewSession: () => mockChatId === null,
    chat: () => mockChatId,
    agent: () => null,
    project: () => null,
  }),
}));
jest.mock("@/lib/integrations/hooks", () => ({
  ...jest.requireActual<typeof import("@/lib/integrations/hooks")>(
    "@/lib/integrations/hooks"
  ),
  useAgentIntegrationIds: () => ({
    integrationIds: [],
    isLoading: false,
    error: undefined,
  }),
  useAgentChatIntegrations: () => ({
    integrationIds: mockIntegrations.map((integration) => integration.id),
    integrations: mockIntegrations,
    isLoading: false,
    error: undefined,
    refresh: jest.fn(),
  }),
}));
jest.mock("@/lib/agents/hooks", () => ({ useActiveAgent: () => undefined }));
const mockProjectsContext: {
  currentMessageFiles: ProjectFile[];
  setCurrentMessageFiles: jest.Mock;
} = { currentMessageFiles: [], setCurrentMessageFiles: jest.fn() };
jest.mock("@/lib/projects/providers", () => ({
  useProjectsContext: () => mockProjectsContext,
}));
jest.mock("@/lib/connectors/hooks", () => ({
  useAvailableSources: () => ({ isLoading: true }),
}));
jest.mock("@/refresh-components/popovers/FilePickerPopover", () => ({
  __esModule: true,
  default: () => null,
}));
let mockOnPickIntegration: ((integration: MemberIntegration) => void) | null =
  null;
jest.mock("@/lib/tools/components", () => ({
  ToolsPopover: ({
    onPickIntegration,
  }: {
    onPickIntegration: (integration: MemberIntegration) => void;
  }) => {
    mockOnPickIntegration = onPickIntegration;
    return <span data-testid="tools-popover" />;
  },
}));

const agent: MinimalAgent = {
  id: 0,
  name: "Default Chat",
  description: "",
  tools: [storedMcpTool],
  starter_messages: null,
  document_sets: [],
  is_public: true,
  is_listed: true,
  display_priority: null,
  is_featured: false,
  builtin_persona: true,
  owner: null,
  owner_group: null,
  user_permission: "VIEWER",
};

function Composer({
  agentId = 0,
  tools = agent.tools,
  inputBarRef,
  chatState = "input",
  disabled = false,
  onSubmit = jest.fn(),
  queueOverride,
  initialContent,
  lockedTooltip,
  setPresentingDocument,
  optionsLoaded,
  initialContentLoading,
}: {
  agentId?: number;
  tools?: MinimalAgent["tools"];
  inputBarRef?: React.Ref<AppInputBarHandle>;
  chatState?: ChatState;
  disabled?: boolean;
  onSubmit?: AppInputBarProps["onSubmit"];
  queueOverride?: ChatSessionQueue;
  initialContent?: ComposedMessage;
  lockedTooltip?: string;
  setPresentingDocument?: AppInputBarProps["setPresentingDocument"];
  optionsLoaded?: boolean;
  initialContentLoading?: boolean;
}) {
  const configuration = useToolConfiguration(agentId);
  const llmManager = useLlmManager();
  const sessionQueue = useChatSessionQueue(false);
  const queue = queueOverride ?? sessionQueue;
  return (
    <>
      <Button
        onClick={() =>
          configuration.setToolState(storedMcpTool.id, () => "preferred")
        }
      >
        Prefer selected tool
      </Button>
      <output aria-label="Stored preferred tool">
        {configuration.preferredToolId}
      </output>
      <AppInputBar
        ref={inputBarRef}
        activeAgent={{ ...agent, id: agentId, tools }}
        toolConfiguration={
          optionsLoaded === undefined
            ? configuration
            : { ...configuration, optionsLoaded }
        }
        llmManager={llmManager}
        stopGenerating={jest.fn()}
        onSubmit={onSubmit}
        handleFileUpload={jest.fn()}
        chatState={chatState}
        disabled={disabled}
        queue={queue}
        initialContent={initialContent}
        initialContentLoading={initialContentLoading}
        lockedTooltip={lockedTooltip}
        setPresentingDocument={setPresentingDocument}
      />
    </>
  );
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  mockUser = { id: "test-user", preferences: {} };
  mockChatSkills = NO_SKILLS;
  mockIntegrations = [];
  mockIncognitoEnabled = false;
  mockSearchResults = false;
  mockSttEnabled = false;
  mockMicrophone = null;
  mockProjectsContext.currentMessageFiles = [];
  mockProjectsContext.setCurrentMessageFiles.mockClear();
  mockChatId = null;
  mockSettings = { appName: "Onyx" };
  mockHandoff = NO_HANDOFF;
});

test("a large paste becomes a tile when the preference is not set", async () => {
  const user = setupUser();
  render(<Composer />);
  await user.click(screen.getByRole("textbox"));
  const large = "line 1\nline 2\nline 3\nline 4";
  await user.paste(large);
  const tile = screen
    .getByRole("textbox")
    .querySelector<HTMLElement>("[data-rich-tile]");
  expect(tile).toHaveAttribute("data-text", large);
});

function projectFile(id: string): ProjectFile {
  return {
    id,
    name: `${id}.txt`,
    project_id: null,
    user_id: null,
    file_id: `${id}-file-id`,
    created_at: "2026-01-01T00:00:00Z",
    status: UserFileStatus.COMPLETED,
    file_type: "text/plain",
    last_accessed_at: "2026-01-01T00:00:00Z",
    chat_file_type: ChatFileType.PLAIN_TEXT,
    token_count: null,
    chunk_count: null,
  };
}

test("a link replaces the draft the composer shows, with its files", async () => {
  mockProjectsContext.currentMessageFiles = [projectFile("draft-file")];
  const { rerender } = render(<Composer />);
  await setupUser().type(screen.getByRole("textbox"), "old draft");
  mockProjectsContext.setCurrentMessageFiles.mockClear();
  rerender(
    <Composer
      initialContent={{
        message: "Summarize the file",
        mentions: [
          { type: "library_file", artifact_id: "lib-1", name: "Duck.pptx" },
        ],
      }}
    />
  );
  await waitFor(() =>
    expect(screen.getByRole("textbox")).toHaveTextContent("Summarize the file")
  );
  expect(screen.getByRole("textbox")).not.toHaveTextContent("old draft");
  const update = mockProjectsContext.setCurrentMessageFiles.mock.lastCall?.[0];
  const files: ProjectFile[] =
    typeof update === "function" ? update([projectFile("draft-file")]) : update;
  expect(files).toEqual([]);
  expect(screen.getByText("Duck.pptx")).toBeInTheDocument();
});

test("text typed while a link's Library file loads stays, and the file attaches", async () => {
  const { rerender } = render(
    <Composer initialContent={{ message: "", mentions: [] }} />
  );
  await setupUser().type(screen.getByRole("textbox"), "my question");
  mockProjectsContext.setCurrentMessageFiles.mockClear();

  rerender(
    <Composer
      initialContent={{
        message: "",
        mentions: [
          { type: "library_file", artifact_id: "lib-1", name: "Duck.pptx" },
        ],
      }}
    />
  );

  expect(await screen.findByText("Duck.pptx")).toBeInTheDocument();
  expect(screen.getByRole("textbox")).toHaveTextContent(/^my question$/);
  expect(mockProjectsContext.setCurrentMessageFiles).not.toHaveBeenCalled();
});

const DUCK = {
  type: "library_file" as const,
  artifact_id: "lib-1",
  name: "Duck.pptx",
};

test("a send waits while the link's Library file loads", async () => {
  const onSubmit = jest.fn();
  const { rerender } = render(
    <Composer
      onSubmit={onSubmit}
      initialContent={{ message: "", mentions: [] }}
      initialContentLoading
    />
  );
  const user = setupUser();
  await user.type(screen.getByRole("textbox"), "my question{Enter}");
  expect(onSubmit).not.toHaveBeenCalled();
  expect(document.getElementById("onyx-chat-input-send-button")).toBeDisabled();

  rerender(
    <Composer
      onSubmit={onSubmit}
      initialContent={{ message: "", mentions: [DUCK] }}
    />
  );
  await user.type(screen.getByRole("textbox"), "{Enter}");
  expect(onSubmit).toHaveBeenCalledWith({
    message: "my question",
    mentions: [DUCK],
  });
});

test("an edit of a link's text stays when the user loads", async () => {
  mockUser = null;
  const initialContent = { message: "Summarize", mentions: [DUCK] };
  const { rerender } = render(<Composer initialContent={initialContent} />);
  await setupUser().type(screen.getByRole("textbox"), " this file");

  mockUser = { id: "test-user", preferences: {} };
  rerender(<Composer initialContent={initialContent} />);

  expect(screen.getByRole("textbox")).toHaveTextContent(
    /^Summarize this file$/
  );
  expect(screen.getAllByText("Duck.pptx")).toHaveLength(1);
});

test("text returned to a chat that the user left keeps its newer Library-only draft", async () => {
  const store = useChatSessionStore.getState();
  store.createSession("left-session");
  store.setCurrentSession("left-session");
  mockChatId = "left-session";
  const submitted = deferred<boolean>();
  const queue: ChatSessionQueue = {
    enabled: true,
    messages: [],
    error: null,
    busy: false,
    needsResponseSelection: false,
    submit: () => submitted.promise,
    withdraw: jest.fn(),
    interrupt: jest.fn(),
  };
  const { unmount } = render(
    <Composer chatState="streaming" queueOverride={queue} />
  );
  await setupUser().type(screen.getByRole("textbox"), "queued text{Enter}");
  unmount();
  const key = draftKey("chat", ":test-user:left-session");
  localStorage.setItem(key, JSON.stringify({ message: "", mentions: [DUCK] }));

  await act(async () => submitted.resolve(false));

  expect(JSON.parse(localStorage.getItem(key) ?? "null")).toMatchObject({
    message: "queued text",
    mentions: [DUCK],
  });
  act(() => store.setCurrentSession(null));
});

function libraryChild(
  kind: "file" | "folder",
  id: string,
  name: string
): LibraryChild {
  return {
    kind,
    id,
    name,
    updated_at: "2026-12-01T00:00:00Z",
    size: null,
    mime_type: null,
    file_id: null,
    searchable: true,
    location: [{ id: "root", name: "My files" }],
    newest_made_by_onyx: false,
  };
}

test("an immediate reload restores draft text and completed uploads", async () => {
  const uploading = {
    ...projectFile("uploading-file"),
    status: UserFileStatus.UPLOADING,
  };
  const first = render(<Composer />);
  const processing = {
    ...projectFile("processing-file"),
    status: UserFileStatus.PROCESSING,
  };
  mockProjectsContext.currentMessageFiles = [
    projectFile("draft-file"),
    processing,
    uploading,
  ];
  first.rerender(<Composer />);
  await setupUser().type(screen.getByRole("textbox"), "unsent text");
  first.unmount();

  expect(sessionStorage.length).toBe(0);
  mockProjectsContext.currentMessageFiles = [];
  render(<Composer />);
  expect(screen.getByRole("textbox")).toHaveTextContent("unsent text");
  const restoreFiles =
    mockProjectsContext.setCurrentMessageFiles.mock.lastCall?.[0];
  expect(restoreFiles([])).toEqual([projectFile("draft-file"), processing]);
  const currentFiles = [projectFile("new-attachment")];
  expect(restoreFiles(currentFiles)).toBe(currentFiles);
});

test("an uploading file shows its progress, and its remove control cancels the upload", async () => {
  const uploading = {
    ...projectFile("temp_upload"),
    status: UserFileStatus.UPLOADING,
  };
  const upload = trackUpload([uploading.id]);
  act(() => upload.options.onProgress(0.42));
  mockProjectsContext.currentMessageFiles = [uploading];
  render(<Composer />);

  expect(screen.getByText("42%")).toBeInTheDocument();
  await setupUser().click(screen.getByRole("button", { name: "Remove" }));

  expect(upload.options.signal.aborted).toBe(true);
  const removeFile =
    mockProjectsContext.setCurrentMessageFiles.mock.lastCall?.[0];
  expect(removeFile([uploading])).toEqual([]);
  upload.finish();
});

test("an attached file opens in the viewer, and a file in processing does not", async () => {
  const processing = {
    ...projectFile("pending"),
    status: UserFileStatus.PROCESSING,
  };
  mockProjectsContext.currentMessageFiles = [projectFile("notes"), processing];
  const setPresentingDocument = jest.fn();
  render(<Composer setPresentingDocument={setPresentingDocument} />);

  expect(screen.getByText("pending.txt").closest("[role='button']")).toBeNull();
  await setupUser().click(screen.getByRole("button", { name: /notes\.txt/ }));

  expect(setPresentingDocument).toHaveBeenCalledTimes(1);
  expect(setPresentingDocument).toHaveBeenCalledWith({
    document_id: "project_file__notes-file-id",
    semantic_identifier: "notes.txt",
    file_id: "notes-file-id",
  });
});

test("attached files send with no text", async () => {
  mockProjectsContext.currentMessageFiles = [projectFile("notes")];
  const onSubmit = jest.fn();
  render(<Composer onSubmit={onSubmit} />);

  const send = document.getElementById("onyx-chat-input-send-button");
  expect(send).toBeEnabled();
  await setupUser().click(send!);

  expect(onSubmit).toHaveBeenCalledTimes(1);
  expect(onSubmit).toHaveBeenCalledWith(
    expect.objectContaining({ message: "" })
  );
});

test("an attached Library file sends with no text", async () => {
  const onSubmit = jest.fn();
  render(
    <Composer
      onSubmit={onSubmit}
      initialContent={{
        message: "",
        mentions: [
          { type: "library_file", artifact_id: "lib-1", name: "Duck.pptx" },
        ],
      }}
    />
  );
  await screen.findByText("Duck.pptx");

  const send = document.getElementById("onyx-chat-input-send-button");
  expect(send).toBeEnabled();
  await setupUser().click(send!);

  expect(onSubmit).toHaveBeenCalledWith({
    message: "",
    mentions: [
      { type: "library_file", artifact_id: "lib-1", name: "Duck.pptx" },
    ],
  });
});

test("a composer with no text and no files does not send", () => {
  mockProjectsContext.currentMessageFiles = [];
  render(<Composer />);

  expect(document.getElementById("onyx-chat-input-send-button")).toBeDisabled();
});

test("files that still upload do not send", () => {
  mockProjectsContext.currentMessageFiles = [
    { ...projectFile("temp_upload"), status: UserFileStatus.UPLOADING },
  ];
  render(<Composer />);

  expect(document.getElementById("onyx-chat-input-send-button")).toBeDisabled();
});

test("an attached Library file opens in the chat's panel, not a new tab", async () => {
  const openFile = jest.fn();
  const windowOpen = jest.spyOn(window, "open").mockReturnValue(null);
  jest.spyOn(global, "fetch").mockResolvedValue(
    new Response(JSON.stringify({ artifact_id: "lib-1" }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    })
  );
  render(
    <PublishedFilesPanelContext.Provider
      value={{ chatId: null, openFile, showFiles: jest.fn() }}
    >
      <Composer
        setPresentingDocument={jest.fn()}
        initialContent={{
          message: "Summarize",
          mentions: [
            { type: "library_file", artifact_id: "lib-1", name: "notes.md" },
          ],
        }}
      />
    </PublishedFilesPanelContext.Provider>
  );

  await setupUser().click(
    await screen.findByRole("button", { name: /notes\.md/ })
  );

  await waitFor(() =>
    expect(openFile).toHaveBeenCalledWith(
      expect.objectContaining({ artifact_id: "lib-1" }),
      false
    )
  );
  expect(windowOpen).not.toHaveBeenCalled();
  jest.restoreAllMocks();
});

test("an attached Library file opens also where the composer has no file viewer", async () => {
  const openFile = jest.fn();
  jest.spyOn(global, "fetch").mockResolvedValue(
    new Response(JSON.stringify({ artifact_id: "lib-1" }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    })
  );
  render(
    <PublishedFilesPanelContext.Provider
      value={{ chatId: null, openFile, showFiles: jest.fn() }}
    >
      <Composer
        initialContent={{
          message: "Summarize",
          mentions: [
            { type: "library_file", artifact_id: "lib-1", name: "notes.md" },
          ],
        }}
      />
    </PublishedFilesPanelContext.Provider>
  );

  await setupUser().click(
    await screen.findByRole("button", { name: /notes\.md/ })
  );

  await waitFor(() =>
    expect(openFile).toHaveBeenCalledWith(
      expect.objectContaining({ artifact_id: "lib-1" }),
      false
    )
  );
  jest.restoreAllMocks();
});

test("an attached file is not a control when the composer has no viewer", () => {
  mockProjectsContext.currentMessageFiles = [projectFile("notes")];
  render(<Composer />);

  expect(screen.getByText("notes.txt").closest("[role='button']")).toBeNull();
});

test("a composer for another chat drops the files a left composer kept", async () => {
  mockChatId = "chat-a";
  mockProjectsContext.currentMessageFiles = [projectFile("chat-a-file")];
  const first = render(<Composer />);
  await setupUser().type(screen.getByRole("textbox"), "draft for A");
  // Chat A's composer unmounts (e.g. a visit to Settings); the shared
  // attachment list keeps chat A's file.
  first.unmount();

  mockChatId = "chat-b";
  render(<Composer />);
  const restoreFiles =
    mockProjectsContext.setCurrentMessageFiles.mock.lastCall?.[0];
  expect(restoreFiles([projectFile("chat-a-file")])).toEqual([]);
});

test("keeps the query in the editor when an auto-routed search returns", async () => {
  const { rerender } = render(<Composer />);
  await setupUser().type(screen.getByRole("textbox"), "query to refine");
  mockSearchResults = true;
  rerender(<Composer />);
  expect(screen.getByRole("textbox")).toHaveTextContent("query to refine");
});

test("a different account cannot restore the previous account's draft", async () => {
  const first = render(<Composer />);
  await setupUser().type(screen.getByRole("textbox"), "account A draft");
  first.unmount();

  mockUser = { id: "another-user", preferences: {} };
  render(<Composer />);
  expect(screen.getByRole("textbox")).not.toHaveTextContent("account A draft");
});

test("text typed before the user loads stays, and an account change clears it", async () => {
  mockUser = null;
  const { rerender } = render(<Composer />);
  const message = () => screen.getByRole("textbox");
  await setupUser().type(message(), "typed early");

  mockUser = { id: "test-user", preferences: {} };
  rerender(<Composer />);
  expect(message()).toHaveTextContent("typed early");
  expect(localStorage.getItem(draftKey("chat", ":test-user:new"))).toContain(
    "typed early"
  );

  mockUser = { id: "another-user", preferences: {} };
  rerender(<Composer />);
  expect(message()).toBeEmptyDOMElement();
});

describe("a held send of files with no text", () => {
  const sendFiles = () =>
    setupUser().click(document.getElementById("onyx-chat-input-send-button")!);

  test.each([true, false])(
    "ends when the user loads, and the files stay (saved draft: %s)",
    async (hasDraft) => {
      if (hasDraft)
        localStorage.setItem(
          draftKey("chat", ":test-user:new"),
          JSON.stringify({ message: "unsent draft", mentions: [] })
        );
      mockUser = null;
      const files = [projectFile("notes")];
      mockProjectsContext.currentMessageFiles = files;
      const onSubmit = jest.fn();
      const { rerender } = render(
        <Composer onSubmit={onSubmit} optionsLoaded={false} />
      );
      await sendFiles();
      mockProjectsContext.setCurrentMessageFiles.mockClear();

      mockUser = { id: "test-user", preferences: {} };
      rerender(<Composer onSubmit={onSubmit} optionsLoaded />);

      expect(onSubmit).not.toHaveBeenCalled();
      const updates = mockProjectsContext.setCurrentMessageFiles.mock.calls;
      expect(
        updates.reduce(
          (current, [update]) =>
            typeof update === "function" ? update(current) : update,
          files
        )
      ).toEqual(files);
      if (hasDraft)
        expect(screen.getByRole("textbox")).toHaveTextContent("unsent draft");
    }
  );

  test("a Library file alone ends it too when the user loads, and stays", async () => {
    mockUser = null;
    const onSubmit = jest.fn();
    const props = {
      onSubmit,
      initialContent: { message: "", mentions: [DUCK] },
    };
    const { rerender } = render(<Composer {...props} optionsLoaded={false} />);
    await screen.findByText("Duck.pptx");
    await sendFiles();

    mockUser = { id: "test-user", preferences: {} };
    rerender(<Composer {...props} optionsLoaded />);

    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByText("Duck.pptx")).toBeInTheDocument();
  });

  test.each(["", "with text"])(
    "a held send of a Library file goes with the file (text: %p)",
    async (text) => {
      if (text) mockUser = null;
      const onSubmit = jest.fn();
      const props = {
        onSubmit,
        initialContent: { message: "", mentions: [DUCK] },
      };
      const { rerender } = render(
        <Composer {...props} optionsLoaded={false} />
      );
      await screen.findByText("Duck.pptx");
      if (text) await setupUser().type(screen.getByRole("textbox"), text);
      await sendFiles();
      expect(onSubmit).not.toHaveBeenCalled();

      mockUser = { id: "test-user", preferences: {} };
      rerender(<Composer {...props} optionsLoaded />);

      expect(onSubmit).toHaveBeenCalledTimes(1);
      expect(onSubmit).toHaveBeenCalledWith({
        message: text,
        mentions: [DUCK],
      });
    }
  );

  describe("while a link waits to fill the text", () => {
    const link: ComposedMessage = {
      message: "/later ",
      mentions: [{ type: "skill", name: "later", index: 0 }],
    };
    const offerSkill = () => {
      mockChatSkills = {
        skills: [{ kind: "skill", name: "later", description: "", path: "" }],
        integrations: [],
      };
    };

    test("ends when the link fills before the user loads", async () => {
      mockUser = null;
      mockProjectsContext.currentMessageFiles = [projectFile("notes")];
      const onSubmit = jest.fn();
      const props = { onSubmit, initialContent: link };
      const { rerender } = render(
        <Composer {...props} optionsLoaded={false} />
      );
      await sendFiles();
      offerSkill();
      rerender(<Composer {...props} optionsLoaded={false} />);
      mockUser = { id: "test-user", preferences: {} };
      rerender(<Composer {...props} optionsLoaded={false} />);
      rerender(<Composer {...props} optionsLoaded />);

      expect(screen.getByRole("textbox")).toHaveTextContent("later");
      expect(onSubmit).not.toHaveBeenCalled();
    });

    test("goes without the link's text when both load at once", async () => {
      mockProjectsContext.currentMessageFiles = [projectFile("notes")];
      const onSubmit = jest.fn();
      const props = { onSubmit, initialContent: link };
      const { rerender } = render(
        <Composer {...props} optionsLoaded={false} />
      );
      await sendFiles();
      offerSkill();
      rerender(<Composer {...props} optionsLoaded />);

      expect(onSubmit).toHaveBeenCalledTimes(1);
      expect(onSubmit).toHaveBeenCalledWith(
        expect.objectContaining({ message: "", mentions: [] })
      );
    });
  });
});

test("incognito keeps its draft out of storage and restores the regular draft on exit", async () => {
  const user = setupUser();
  const { rerender } = render(<Composer />);
  const message = () => screen.getByRole("textbox");

  await user.type(message(), "regular draft");
  mockIncognitoEnabled = true;
  rerender(<Composer />);
  expect(message()).toBeEmptyDOMElement();

  await user.type(message(), "private draft");
  act(() => window.dispatchEvent(new Event("pagehide")));
  expect(localStorage.getItem(draftKey("chat", ":test-user:new"))).toContain(
    "regular draft"
  );
  expect(
    localStorage.getItem(draftKey("chat", ":test-user:new"))
  ).not.toContain("private draft");
  expect(sessionStorage.length).toBe(0);

  mockIncognitoEnabled = false;
  rerender(<Composer />);
  expect(message()).toHaveTextContent("regular draft");
  expect(message()).not.toHaveTextContent("private draft");
});

describe("edit a sent message in the composer", () => {
  const sentFile = {
    id: "store-sent",
    type: ChatFileType.PLAIN_TEXT,
    name: "sent.txt",
    user_file_id: "user-sent",
  };
  const edit = {
    messageId: 5,
    message: "sent question",
    mentions: [],
    files: [sentFile],
  };

  function startEdit(
    draftFiles: ProjectFile[] = [projectFile("draft-file")],
    chatState: ChatState = "input"
  ) {
    const inputBarRef = createRef<AppInputBarHandle>();
    const onSubmit = jest.fn();
    mockProjectsContext.currentMessageFiles = draftFiles;
    render(
      <Composer
        inputBarRef={inputBarRef}
        onSubmit={onSubmit}
        chatState={chatState}
      />
    );
    return { inputBarRef, onSubmit };
  }

  test("does not start while a queued message is withdrawn for an edit", async () => {
    const store = useChatSessionStore.getState();
    store.createSession("queue-session");
    store.setCurrentSession("queue-session");
    const withdrawal = deferred<PendingChatMessage | null>();
    const queued: PendingChatMessage = {
      id: "queued-1",
      message: "queued text",
      delivery: "queue",
      target_response_id: null,
      llm_override: null,
      mentions: [],
    };
    const queue: ChatSessionQueue = {
      enabled: true,
      messages: [queued],
      error: null,
      busy: false,
      needsResponseSelection: false,
      submit: jest.fn(),
      withdraw: () => withdrawal.promise,
      interrupt: jest.fn(),
    };
    const inputBarRef = createRef<AppInputBarHandle>();
    mockProjectsContext.currentMessageFiles = [];
    render(<Composer inputBarRef={inputBarRef} queueOverride={queue} />);
    await setupUser().click(
      screen.getByRole("button", { name: "Edit queued message: queued text" })
    );

    act(() => inputBarRef.current?.editMessage(edit));

    expect(
      screen.queryByText("Editing in the composer")
    ).not.toBeInTheDocument();
    await act(async () => withdrawal.resolve(null));
    act(() => useChatSessionStore.getState().setCurrentSession(null));
  });

  test("Escape ends the edit when the text starts with /", async () => {
    const { inputBarRef } = startEdit([]);
    act(() => inputBarRef.current?.editMessage(edit));
    const user = setupUser();
    await user.clear(screen.getByRole("textbox"));
    await user.type(screen.getByRole("textbox"), "/x");

    await user.keyboard("{Escape}");

    expect(
      screen.queryByText("Editing in the composer")
    ).not.toBeInTheDocument();
  });

  test("does not start while a response streams", () => {
    const { inputBarRef } = startEdit([], "streaming");
    act(() => inputBarRef.current?.editMessage(edit));
    expect(
      screen.queryByText("Editing in the composer")
    ).not.toBeInTheDocument();
    expect(screen.getByRole("textbox")).not.toHaveTextContent("sent question");
  });

  test("a draft file still processing comes back live after the edit", async () => {
    const processing = {
      ...projectFile("processing-file"),
      status: UserFileStatus.PROCESSING,
    };
    const { inputBarRef } = startEdit([processing]);
    act(() => inputBarRef.current?.editMessage(edit));

    await setupUser().keyboard("{Escape}");

    expect(lastFiles()).toEqual([processing]);
  });

  test("a draft file that finished uploading during the edit comes back uploaded", async () => {
    const uploading = {
      ...projectFile("temp_draft"),
      temp_id: "temp_draft",
      status: UserFileStatus.UPLOADING,
    };
    const upload = trackUpload(["temp_draft"]);
    const { inputBarRef } = startEdit([uploading]);
    act(() => inputBarRef.current?.editMessage(edit));
    const uploaded = {
      ...projectFile("user-draft"),
      temp_id: "temp_draft",
      status: UserFileStatus.PROCESSING,
    };
    act(() => upload.finish([uploaded]));

    await setupUser().keyboard("{Escape}");

    expect(lastFiles()).toEqual([uploaded]);
  });

  describe("an abandoned edit forgets its held uploads", () => {
    const uploading = {
      ...projectFile("temp_abandoned"),
      temp_id: "temp_abandoned",
      status: UserFileStatus.UPLOADING,
    };
    const uploaded = {
      ...projectFile("user-abandoned"),
      temp_id: "temp_abandoned",
      status: UserFileStatus.PROCESSING,
    };

    // A result still held comes back from `releaseUploads`; a dropped one does not.
    function heldResult(): ProjectFile[] {
      return releaseUploads([uploading]);
    }

    test("when the composer resets", () => {
      const upload = trackUpload(["temp_abandoned"]);
      const { inputBarRef } = startEdit([uploading]);
      act(() => inputBarRef.current?.editMessage(edit));

      act(() => inputBarRef.current?.reset());
      act(() => upload.finish([uploaded]));

      expect(heldResult()).toEqual([]);
    });

    test("when the chat changes", () => {
      const upload = trackUpload(["temp_abandoned"]);
      mockChatId = "chat-a";
      const inputBarRef = createRef<AppInputBarHandle>();
      mockProjectsContext.currentMessageFiles = [uploading];
      const { rerender } = render(<Composer inputBarRef={inputBarRef} />);
      act(() => inputBarRef.current?.editMessage(edit));

      mockChatId = "chat-b";
      rerender(<Composer inputBarRef={inputBarRef} />);
      act(() => upload.finish([uploaded]));

      expect(heldResult()).toEqual([]);
    });
  });

  test("switching to another version of the edited message ends the edit", async () => {
    const node = (nodeId: number, fields: Partial<Message> = {}): Message => ({
      nodeId,
      messageId: nodeId,
      type: "user",
      message: `version ${nodeId}`,
      files: [],
      toolCall: null,
      packets: [],
      parentNodeId: SYSTEM_NODE_ID,
      childrenNodeIds: [],
      latestChildNodeId: null,
      ...fields,
    });
    const tree = (shown: number) =>
      new Map([
        [
          SYSTEM_NODE_ID,
          node(SYSTEM_NODE_ID, {
            type: "system",
            parentNodeId: null,
            childrenNodeIds: [5, 6],
            latestChildNodeId: shown,
          }),
        ],
        [5, node(5)],
        [6, node(6)],
      ]);
    const store = useChatSessionStore.getState();
    store.createSession("edit-session", { messageTree: tree(5) });
    store.setCurrentSession("edit-session");
    const { inputBarRef } = startEdit();
    await setupUser().type(screen.getByRole("textbox"), "my draft");
    act(() => inputBarRef.current?.editMessage(edit));
    expect(screen.getByText("Editing in the composer")).toBeInTheDocument();

    act(() =>
      useChatSessionStore
        .getState()
        .updateSessionMessageTree("edit-session", tree(6))
    );

    expect(
      screen.queryByText("Editing in the composer")
    ).not.toBeInTheDocument();
    expect(screen.getByRole("textbox")).toHaveTextContent("my draft");
    act(() => useChatSessionStore.getState().setCurrentSession(null));
  });

  describe("while Up recalls a sent message", () => {
    function openSentChat() {
      const sent: Message = {
        nodeId: 5,
        messageId: 5,
        type: "user",
        message: "recalled question",
        files: [],
        toolCall: null,
        packets: [],
        parentNodeId: null,
        childrenNodeIds: [],
        latestChildNodeId: null,
      };
      const store = useChatSessionStore.getState();
      store.createSession("recall-session", {
        messageTree: new Map([[5, sent]]),
      });
      store.setCurrentSession("recall-session");
    }
    function startRecall() {
      openSentChat();
      return startEdit([]);
    }
    afterEach(() =>
      act(() => useChatSessionStore.getState().setCurrentSession(null))
    );

    test("the text typed before Up stays when the user loads", async () => {
      openSentChat();
      mockUser = null;
      const inputBarRef = createRef<AppInputBarHandle>();
      const { rerender } = render(<Composer inputBarRef={inputBarRef} />);
      const textbox = screen.getByRole("textbox");
      await setupUser().type(textbox, "typed early");
      act(() => inputBarRef.current?.recall("previous"));
      expect(textbox).toHaveTextContent("recalled question");

      mockUser = { id: "test-user", preferences: {} };
      rerender(<Composer inputBarRef={inputBarRef} />);
      act(() => inputBarRef.current?.recall("next"));
      expect(textbox).toHaveTextContent("typed early");
    });

    test("a paste makes the recalled text the draft", async () => {
      const { inputBarRef } = startRecall();
      const user = setupUser();
      await user.type(screen.getByRole("textbox"), "my draft");
      act(() => inputBarRef.current?.recall("previous"));
      expect(screen.getByRole("textbox")).toHaveTextContent(
        "recalled question"
      );

      await user.paste(" and more");
      act(() => inputBarRef.current?.recall("next"));

      const textbox = screen.getByRole("textbox");
      expect(textbox).toHaveTextContent("and more");
      expect(textbox).toHaveTextContent("recalled question");
    });

    test("an edit sets the draft aside, not the recalled text", async () => {
      const { inputBarRef } = startRecall();
      const user = setupUser();
      await user.type(screen.getByRole("textbox"), "my draft");
      act(() => inputBarRef.current?.recall("previous"));

      act(() => inputBarRef.current?.editMessage(edit));
      expect(screen.getByRole("textbox")).toHaveTextContent("sent question");
      await user.keyboard("{Escape}");

      expect(screen.getByRole("textbox")).toHaveTextContent("my draft");
    });
  });

  test("a reload keeps an edit of a message older than the loaded page", () => {
    const newer: Message = {
      nodeId: 30,
      messageId: 30,
      type: "user",
      message: "newer question",
      files: [],
      toolCall: null,
      packets: [],
      parentNodeId: null,
      childrenNodeIds: [],
      latestChildNodeId: null,
    };
    const inputBarRef = createRef<AppInputBarHandle>();
    mockProjectsContext.currentMessageFiles = [];
    const first = render(<Composer inputBarRef={inputBarRef} />);
    act(() => inputBarRef.current?.editMessage(edit));
    first.unmount();
    // The first page after a reload holds only the newer messages.
    const store = useChatSessionStore.getState();
    store.createSession("paged-session", {
      messageTree: new Map([[30, newer]]),
    });
    store.setCurrentSession("paged-session");

    render(<Composer />);

    expect(screen.getByText("Editing in the composer")).toBeInTheDocument();
    expect(screen.getByRole("textbox")).toHaveTextContent("sent question");
    act(() => useChatSessionStore.getState().setCurrentSession(null));
  });

  test("a draft file that finished uploading during the edit survives a remount", async () => {
    const uploading = {
      ...projectFile("temp_saved"),
      temp_id: "temp_saved",
      status: UserFileStatus.UPLOADING,
    };
    const upload = trackUpload(["temp_saved"]);
    mockProjectsContext.currentMessageFiles = [uploading];
    const inputBarRef = createRef<AppInputBarHandle>();
    const first = render(<Composer inputBarRef={inputBarRef} />);
    act(() => inputBarRef.current?.editMessage(edit));
    const uploaded = {
      ...projectFile("user-saved"),
      temp_id: "temp_saved",
      status: UserFileStatus.PROCESSING,
    };
    act(() => upload.finish([uploaded]));
    first.unmount();

    render(<Composer />);
    await setupUser().click(
      screen.getByRole("button", { name: "Cancel editing message" })
    );

    expect(lastFiles()).toEqual([uploaded]);
  });

  function lastFiles(): ProjectFile[] {
    const next = mockProjectsContext.setCurrentMessageFiles.mock.lastCall?.[0];
    return typeof next === "function" ? next([]) : next;
  }

  test("loads the text and files and shows the banner; Cancel restores the draft", async () => {
    const { inputBarRef } = startEdit();
    const user = setupUser();
    await user.type(screen.getByRole("textbox"), "my draft");

    act(() => inputBarRef.current?.editMessage(edit));

    expect(screen.getByRole("textbox")).toHaveTextContent("sent question");
    expect(lastFiles()).toEqual([
      expect.objectContaining({
        id: "user-sent",
        file_id: "store-sent",
        name: "sent.txt",
      }),
    ]);
    expect(screen.getByText("Editing in the composer")).toBeInTheDocument();

    await user.click(
      screen.getByRole("button", { name: "Cancel editing message" })
    );

    expect(screen.getByRole("textbox")).toHaveTextContent("my draft");
    expect(lastFiles()).toEqual([projectFile("draft-file")]);
    expect(
      screen.queryByText("Editing in the composer")
    ).not.toBeInTheDocument();
  });

  test("Escape cancels the edit", async () => {
    const { inputBarRef } = startEdit();
    const user = setupUser();
    await user.type(screen.getByRole("textbox"), "my draft");
    act(() => inputBarRef.current?.editMessage(edit));

    await user.keyboard("{Escape}");

    expect(screen.getByRole("textbox")).toHaveTextContent("my draft");
    expect(
      screen.queryByText("Editing in the composer")
    ).not.toBeInTheDocument();
  });

  test("an edit keeps its own integration when the draft names another with the same name", async () => {
    const { inputBarRef, onSubmit } = startEdit([]);
    act(() =>
      mockOnPickIntegration!(
        makeMemberIntegration({
          id: 11,
          name: "Weather",
          status: {
            state: "connected",
            reason: null,
            uses_organization_connection: false,
          },
        })
      )
    );
    act(() =>
      inputBarRef.current?.editMessage({
        messageId: 5,
        message: "/Weather ",
        mentions: [
          { type: "integration", integration_id: 22, name: "Weather" },
        ],
        files: [],
      })
    );

    await setupUser().keyboard("{Enter}");

    expect(onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({
        mentions: [
          {
            type: "integration",
            integration_id: 22,
            name: "Weather",
            index: 0,
          },
        ],
        messageIdToResend: 5,
      })
    );
  });

  test("send resends the edited text as an edit, then restores the draft", async () => {
    const { inputBarRef, onSubmit } = startEdit();
    const user = setupUser();
    await user.type(screen.getByRole("textbox"), "my draft");
    act(() => inputBarRef.current?.editMessage(edit));

    await user.keyboard(" again{Enter}");

    expect(onSubmit).toHaveBeenCalledWith({
      message: "sent question again",
      mentions: [],
      messageIdToResend: 5,
    });
    expect(screen.getByRole("textbox")).toHaveTextContent("my draft");
    expect(lastFiles()).toEqual([projectFile("draft-file")]);
    expect(
      screen.queryByText("Editing in the composer")
    ).not.toBeInTheDocument();
  });

  test("a rejected edit comes back as the same edit", async () => {
    const { inputBarRef } = startEdit();
    const user = setupUser();
    await user.type(screen.getByRole("textbox"), "my draft");
    act(() => inputBarRef.current?.editMessage(edit));
    await user.keyboard("{Enter}");

    act(() =>
      inputBarRef.current?.restore({
        message: "sent question",
        mentions: [],
        files: [],
        messageIdToResend: 5,
      })
    );

    expect(screen.getByRole("textbox")).toHaveTextContent("sent question");
    expect(screen.getByText("Editing in the composer")).toBeInTheDocument();
    await user.click(
      screen.getByRole("button", { name: "Cancel editing message" })
    );
    expect(screen.getByRole("textbox")).toHaveTextContent("my draft");
  });

  test("a reset for a new chat ends the edit", async () => {
    const { inputBarRef, onSubmit } = startEdit();
    act(() => inputBarRef.current?.editMessage(edit));

    act(() => inputBarRef.current?.reset());
    await setupUser().type(screen.getByRole("textbox"), "new question{Enter}");

    expect(
      screen.queryByText("Editing in the composer")
    ).not.toBeInTheDocument();
    expect(onSubmit).toHaveBeenCalledWith({
      message: "new question",
      mentions: [],
    });
  });

  test("the edit is saved with the draft and comes back after the composer remounts", () => {
    const inputBarRef = createRef<AppInputBarHandle>();
    const first = render(<Composer inputBarRef={inputBarRef} />);
    act(() => inputBarRef.current?.editMessage(edit));
    first.unmount();

    render(<Composer />);

    expect(screen.getByRole("textbox")).toHaveTextContent("sent question");
    expect(screen.getByText("Editing in the composer")).toBeInTheDocument();
  });
});

describe("restore after a failed send", () => {
  const failedFiles = [projectFile("failed-file")] satisfies ProjectFile[];

  test("puts the message, its picks and its files back into an empty composer", async () => {
    const inputBarRef = createRef<AppInputBarHandle>();
    const onSubmit = jest.fn();
    render(<Composer inputBarRef={inputBarRef} onSubmit={onSubmit} />);
    act(() =>
      inputBarRef.current?.restore({
        message: "failed /code-review message",
        mentions: [{ type: "skill", name: "code-review" }],
        files: failedFiles,
      })
    );
    const input = screen.getByRole("textbox");
    expect(input).toHaveTextContent("failed code-review message");
    expect(mockProjectsContext.setCurrentMessageFiles).toHaveBeenCalledWith(
      failedFiles
    );

    await setupUser().type(input, "{Enter}");
    expect(onSubmit).toHaveBeenCalledWith({
      message: "failed /code-review message",
      mentions: [{ type: "skill", name: "code-review", index: 7 }],
    });
  });

  test("keeps text typed while the send was pending", async () => {
    const inputBarRef = createRef<AppInputBarHandle>();
    render(<Composer inputBarRef={inputBarRef} />);
    await setupUser().type(screen.getByRole("textbox"), "newer draft");
    mockProjectsContext.setCurrentMessageFiles.mockClear();
    act(() =>
      inputBarRef.current?.restore({
        message: "failed message",
        mentions: [],
        files: failedFiles,
      })
    );
    expect(screen.getByRole("textbox")).toHaveTextContent("newer draft");
    expect(screen.getByRole("textbox")).not.toHaveTextContent("failed message");
    expect(mockProjectsContext.setCurrentMessageFiles).not.toHaveBeenCalled();
  });

  test("keeps files attached while the send was pending", () => {
    mockProjectsContext.currentMessageFiles = [
      projectFile("newer-file"),
    ] satisfies ProjectFile[];
    const inputBarRef = createRef<AppInputBarHandle>();
    render(<Composer inputBarRef={inputBarRef} />);
    mockProjectsContext.setCurrentMessageFiles.mockClear();
    act(() =>
      inputBarRef.current?.restore({
        message: "failed message",
        mentions: [],
        files: failedFiles,
      })
    );
    expect(screen.getByRole("textbox")).not.toHaveTextContent("failed message");
    expect(mockProjectsContext.setCurrentMessageFiles).not.toHaveBeenCalled();
  });
});

test.each([
  ["input", false, "true"],
  ["streaming", false, "false"],
  ["cancelling", false, "false"],
  ["input", true, "false"],
] as const)(
  "the composer accepts a normal send only when idle and enabled (%s, disabled=%s)",
  (chatState, disabled, accepts) => {
    const { container } = render(
      <Composer chatState={chatState} disabled={disabled} />
    );
    expect(container.querySelector("#onyx-chat-input")).toHaveAttribute(
      "data-accepts-send",
      accepts
    );
  }
);

/** What a Try in chat link (`skillChatHref`) puts in the composer. */
function skillLink(name: string): ComposedMessage {
  return {
    message: `/${name} `,
    mentions: [{ type: "skill", name, index: 0 }],
  };
}

describe("`/` skill mentions", () => {
  // jsdom has no layout, so ranges cannot measure the caret.
  const rangeRect = Range.prototype.getBoundingClientRect;
  beforeAll(() => {
    Range.prototype.getBoundingClientRect = () => new DOMRect();
  });
  afterAll(() => {
    Range.prototype.getBoundingClientRect = rangeRect;
  });

  beforeEach(() => {
    mockUser = { id: "test-user", preferences: {} };
    mockChatSkills = {
      ...NO_SKILLS,
      skills: [
        {
          kind: "skill",
          name: "code-review",
          description: "Review code",
          path: "",
        },
      ],
    };
  });

  async function pickCodeReview(user: ReturnType<typeof setupUser>) {
    await user.type(screen.getByRole("textbox"), "use /co");
    await user.click(await screen.findByTestId("skill-picker-row-code-review"));
  }

  function skillTiles() {
    return screen
      .getByRole("textbox")
      .querySelectorAll('[data-mention-type="skill"]');
  }

  test("a new chat from a skill link starts with that skill picked", () => {
    render(<Composer initialContent={skillLink("code-review")} />);

    expect(skillTiles()).toHaveLength(1);
    expect(skillTiles()[0]).toHaveTextContent("code-review");
  });

  test("an old `@name` message comes back as a tile that sends `/name`", async () => {
    const onSubmit = jest.fn();
    render(
      <Composer
        onSubmit={onSubmit}
        initialContent={{
          message: "use @code-review now",
          mentions: [{ type: "skill", name: "code-review" }],
        }}
      />
    );
    expect(skillTiles()).toHaveLength(1);
    const input = screen.getByRole("textbox");
    await waitFor(() => expect(window.getSelection()?.anchorNode).toBe(input));

    await setupUser().keyboard("{Enter}");

    expect(onSubmit).toHaveBeenCalledWith({
      message: "use /code-review now",
      mentions: [{ type: "skill", name: "code-review", index: 4 }],
    });
  });

  test("a skill link waits for the composer, then puts the caret after the skill", async () => {
    const { rerender } = render(
      <Composer initialContent={skillLink("code-review")} disabled />
    );
    rerender(<Composer initialContent={skillLink("code-review")} />);
    const input = screen.getByRole("textbox");
    await waitFor(() => {
      const selection = window.getSelection();
      expect(selection?.anchorNode).toBe(input);
      expect(selection?.anchorOffset).toBe(input.childNodes.length);
    });

    await setupUser().keyboard("now");

    expect(skillTiles()).toHaveLength(1);
    expect(input).toHaveTextContent(/code-review now$/);
  });

  test("text typed while a skill link waits for the skills stays", async () => {
    const skills = mockChatSkills;
    mockChatSkills = NO_SKILLS;
    const { rerender } = render(
      <Composer initialContent={skillLink("code-review")} />
    );
    await setupUser().type(screen.getByRole("textbox"), "my question");

    mockChatSkills = skills;
    rerender(<Composer initialContent={skillLink("code-review")} />);

    expect(screen.getByRole("textbox")).toHaveTextContent(/^my question$/);
    expect(skillTiles()).toHaveLength(0);
  });

  test("a skill link opened from another chat fills the composer that stays mounted", async () => {
    mockChatId = "chat-a";
    const { rerender } = render(<Composer />);
    await setupUser().type(screen.getByRole("textbox"), "chat A text");

    mockChatId = null;
    rerender(<Composer initialContent={skillLink("code-review")} />);

    expect(skillTiles()).toHaveLength(1);
    expect(screen.getByRole("textbox")).not.toHaveTextContent("chat A text");
  });

  test("the same skill link fills the composer again after a visit without it", () => {
    const { rerender } = render(
      <Composer initialContent={skillLink("code-review")} />
    );
    expect(skillTiles()).toHaveLength(1);

    rerender(<Composer />);
    expect(skillTiles()).toHaveLength(0);
    rerender(<Composer initialContent={skillLink("code-review")} />);

    expect(skillTiles()).toHaveLength(1);
  });

  test("a skill link leaves the saved new-chat draft as it was", async () => {
    const first = render(<Composer />);
    await setupUser().type(screen.getByRole("textbox"), "my draft");
    first.unmount();
    const saved = localStorage.getItem(draftKey("chat", ":test-user:new"));
    expect(saved).toContain("my draft");

    render(<Composer initialContent={skillLink("code-review")} />);
    expect(skillTiles()).toHaveLength(1);
    expect(screen.getByRole("textbox")).not.toHaveTextContent("my draft");
    await setupUser().keyboard("now");

    expect(localStorage.getItem(draftKey("chat", ":test-user:new"))).toBe(
      saved
    );
  });

  test("a picked skill's tile shows its name without the `/`", () => {
    render(<Composer initialContent={skillLink("code-review")} />);

    expect(skillTiles()[0]).toHaveTextContent(/^code-review$/);
  });

  test("a skill link the `/` menu does not offer leaves the composer empty", () => {
    render(<Composer initialContent={skillLink("unknown-skill")} />);

    expect(skillTiles()).toHaveLength(0);
    expect(screen.getByRole("textbox")).toHaveTextContent("");
  });

  test("`@` attaches a Library folder or file and takes its words out", async () => {
    mockLibraryItems = [
      libraryChild("file", "f-2", "waterplants.md"),
      libraryChild("folder", "d-1", "Plans"),
      libraryChild("file", "f-1", "Launch plan.md"),
    ];
    render(<Composer />);
    const user = setupUser();
    const input = screen.getByRole("textbox");

    await user.type(input, "read @pla");
    const popover = await screen.findByTestId("skill-picker-popover");
    expect(popover).toHaveTextContent("Library");
    // A name that starts with the query first, then one with a word that
    // does, then any other match.
    expect(
      within(popover)
        .getAllByTestId(/^library-picker-row-/)
        .map((row) => row.dataset.testid)
    ).toEqual([
      "library-picker-row-d-1",
      "library-picker-row-f-1",
      "library-picker-row-f-2",
    ]);

    // A query can hold the spaces of a name.
    await user.type(input, "{Backspace}{Backspace}{Backspace}launch pl");
    await waitFor(() =>
      expect(
        within(screen.getByTestId("skill-picker-popover"))
          .getAllByTestId(/^library-picker-row-/)
          .map((row) => row.dataset.testid)
      ).toEqual(["library-picker-row-f-1"])
    );

    // Words that match no row close the menu.
    await user.type(input, "x");
    expect(screen.queryByTestId("skill-picker-popover")).toBeNull();
    await user.type(input, "{Backspace}");
    await screen.findByTestId("skill-picker-popover");

    fireEvent.mouseDown(screen.getByTestId("library-picker-row-f-1"));
    await waitFor(() => expect(input).toHaveTextContent(/^read\s*$/));
    expect(screen.getByText("Launch plan.md")).toBeInTheDocument();
    mockLibraryItems = [];
  });

  test("an attached Library file is sent as a mention, and its chip removes it", async () => {
    mockLibraryItems = [libraryChild("file", "f-1", "Launch plan.md")];
    const onSubmit = jest.fn();
    render(<Composer onSubmit={onSubmit} />);
    const user = setupUser();
    const input = screen.getByRole("textbox");

    await user.type(input, "read @launch");
    fireEvent.mouseDown(await screen.findByTestId("library-picker-row-f-1"));
    await waitFor(() => expect(input).toHaveTextContent(/^read\s*$/));
    await user.type(input, "{Enter}");

    expect(onSubmit).toHaveBeenLastCalledWith({
      message: "read",
      mentions: [
        {
          type: "library_file",
          artifact_id: "f-1",
          name: "Launch plan.md",
        },
      ],
    });

    await user.click(screen.getByRole("button", { name: "Remove" }));
    expect(screen.queryByText("Launch plan.md")).toBeNull();
    await user.type(input, "{Enter}");
    expect(onSubmit).toHaveBeenLastCalledWith({
      message: "read",
      mentions: [],
    });
    mockLibraryItems = [];
  });

  test("a reload restores the attached Library items with the draft", async () => {
    mockLibraryItems = [libraryChild("folder", "d-1", "Plans")];
    const first = render(<Composer />);
    await setupUser().type(screen.getByRole("textbox"), "@plans");
    fireEvent.mouseDown(await screen.findByTestId("library-picker-row-d-1"));
    expect(await screen.findByText("Plans")).toBeInTheDocument();
    first.unmount();

    render(<Composer />);
    expect(await screen.findByText("Plans")).toBeInTheDocument();
    mockLibraryItems = [];
  });

  test("Up and Down recall the Library items with the text", async () => {
    const sent: Message = {
      nodeId: 5,
      messageId: 5,
      type: "user",
      message: "old question",
      mentions: [
        { type: "library_file", artifact_id: "f-9", name: "Old plan.md" },
      ],
      files: [],
      toolCall: null,
      packets: [],
      parentNodeId: null,
      childrenNodeIds: [],
      latestChildNodeId: null,
    };
    const store = useChatSessionStore.getState();
    store.createSession("recall-library", {
      messageTree: new Map([[5, sent]]),
    });
    store.setCurrentSession("recall-library");
    mockLibraryItems = [libraryChild("file", "f-1", "Launch plan.md")];
    const inputBarRef = createRef<AppInputBarHandle>();
    render(<Composer inputBarRef={inputBarRef} />);
    const input = screen.getByRole("textbox");
    await setupUser().type(input, "read @launch");
    fireEvent.mouseDown(await screen.findByTestId("library-picker-row-f-1"));
    await waitFor(() => expect(input).toHaveTextContent(/^read\s*$/));

    act(() => inputBarRef.current?.recall("previous"));
    expect(input).toHaveTextContent("old question");
    expect(screen.getByText("Old plan.md")).toBeInTheDocument();
    expect(screen.queryByText("Launch plan.md")).toBeNull();

    act(() => inputBarRef.current?.recall("next"));
    expect(input).toHaveTextContent(/^read\s*$/);
    expect(screen.getByText("Launch plan.md")).toBeInTheDocument();
    expect(screen.queryByText("Old plan.md")).toBeNull();

    // A removed item makes the recalled message the draft.
    act(() => inputBarRef.current?.recall("previous"));
    await setupUser().click(screen.getByRole("button", { name: "Remove" }));
    act(() => inputBarRef.current?.recall("next"));
    expect(input).toHaveTextContent("old question");
    expect(screen.queryByText("Launch plan.md")).toBeNull();
    // The caret moves to the end of the draft after the next frame.
    await act(
      () =>
        new Promise<void>((resolve) => requestAnimationFrame(() => resolve()))
    );
    mockLibraryItems = [];
    act(() => store.setCurrentSession(null));
  });

  test("`@` attaches a Library folder", async () => {
    mockLibraryItems = [libraryChild("folder", "d-1", "Plans")];
    render(<Composer />);
    const user = setupUser();

    await user.type(screen.getByRole("textbox"), "@plans");
    fireEvent.mouseDown(await screen.findByTestId("library-picker-row-d-1"));

    expect(await screen.findByText("Plans")).toBeInTheDocument();
    expect(screen.getByText("Folder")).toBeInTheDocument();
    mockLibraryItems = [];
  });

  test("opens on `/` with the chat skills that start with the query", async () => {
    render(<Composer />);
    const user = setupUser();
    const input = screen.getByRole("textbox");

    await user.type(input, "costs $co (/co @co");
    expect(screen.queryByTestId("skill-picker-popover")).toBeNull();

    await user.type(input, " or /Co");
    expect(await screen.findByTestId("skill-picker-popover")).toHaveTextContent(
      "/code-review"
    );
    await user.type(input, "x");
    expect(screen.queryByTestId("skill-picker-popover")).toBeNull();
  });

  test("fetches the chat skills again on an input focus at most once a minute", async () => {
    mockChatSkills = null;
    let skills: ChatSkill[] = [];
    const fetchSpy = jest
      .spyOn(global, "fetch")
      .mockImplementation(async () => new Response(JSON.stringify(skills)));
    try {
      const skillFetches = () =>
        fetchSpy.mock.calls.filter(
          ([url]) => url === "/api/plugins/chat-skills"
        ).length;
      render(<Composer />);
      await waitFor(() => expect(skillFetches()).toBe(1));

      skills = [
        {
          name: "code-review",
          source: null,
          description: "Review code",
          short_description: null,
          version_id: "v1",
          path: "",
          built_in_skill_id: null,
          plugin_id: null,
        },
      ];
      // The composer takes focus after each send, so a focus within a minute
      // of the last fetch does not fetch.
      const firstFetchAt = Date.now();
      const nowSpy = jest
        .spyOn(Date, "now")
        .mockReturnValue(firstFetchAt + 59_000);
      const input = screen.getByRole("textbox");
      act(() => {
        input.blur();
        input.focus();
      });
      await act(async () => {});
      expect(skillFetches()).toBe(1);

      nowSpy.mockReturnValue(firstFetchAt + 61_000);
      act(() => {
        input.blur();
        input.focus();
      });
      await waitFor(() => expect(skillFetches()).toBe(2));
      const user = setupUser();
      await user.type(input, "use /co");
      expect(
        await screen.findByTestId("skill-picker-row-code-review")
      ).toBeVisible();
    } finally {
      jest.restoreAllMocks();
    }
  });

  test.each([
    {
      name: "opens on a `/` query typed before the chat skills load",
      integrations: [],
      leave: "none",
      opens: true,
    },
    {
      name: "opens on a `/` query typed while only other entries have loaded",
      integrations: [
        makeMemberIntegration({
          id: 7,
          name: "Google Calendar",
          status: {
            state: "connected",
            reason: null,
            uses_organization_connection: false,
          },
        }),
      ],
      leave: "none",
      opens: true,
    },
    {
      name: "stays closed when the input lost the focus and got it back before the skills load",
      integrations: [],
      leave: "focus",
      opens: false,
    },
    {
      name: "stays closed when the caret moved away and back before the skills load",
      integrations: [],
      leave: "caret",
      opens: false,
    },
  ] as const)("$name", async ({ integrations, leave, opens }) => {
    mockChatSkills = null;
    mockIntegrations = [...integrations];
    const skills = deferred<Response>();
    const fetchSpy = jest
      .spyOn(global, "fetch")
      .mockImplementation(async (url) =>
        url === "/api/plugins/chat-skills"
          ? skills.promise
          : new Response(JSON.stringify([]))
      );
    try {
      render(<Composer />);
      await waitFor(() =>
        expect(fetchSpy).toHaveBeenCalledWith("/api/plugins/chat-skills")
      );
      const user = setupUser();
      await user.type(screen.getByRole("textbox"), "use /co");
      expect(screen.queryByTestId("skill-picker-popover")).toBeNull();
      if (leave === "caret") {
        clickAt(0);
        // A browser reports each caret move before the next one.
        fireEvent(document, new Event("selectionchange"));
        clickAt("use /co".length);
      }
      if (leave === "focus") {
        // A browser keeps the editor's selection while a button has the
        // focus; jsdom moves it, so put it back.
        const selection = window.getSelection();
        const caret = selection?.getRangeAt(0).cloneRange();
        act(() =>
          screen.getByRole("button", { name: "Prefer selected tool" }).focus()
        );
        act(() => screen.getByRole("textbox").focus());
        if (caret) {
          selection?.removeAllRanges();
          selection?.addRange(caret);
        }
      }

      await act(async () => {
        skills.resolve(
          new Response(
            JSON.stringify([
              {
                name: "code-review",
                source: null,
                description: "Review code",
                short_description: null,
                version_id: "v1",
                path: "",
                built_in_skill_id: null,
                plugin_id: null,
              } satisfies ChatSkill,
            ])
          )
        );
      });
      if (opens)
        expect(
          await screen.findByTestId("skill-picker-row-code-review")
        ).toBeVisible();
      else expect(screen.queryByTestId("skill-picker-popover")).toBeNull();
    } finally {
      jest.restoreAllMocks();
    }
  });

  test("keeps the input focus handler while the chat skills fetch", async () => {
    mockChatSkills = null;
    const response = deferred<Response>();
    const fetchSpy = jest
      .spyOn(global, "fetch")
      .mockImplementation(() => response.promise);
    try {
      const { result } = renderHook(() => useChatSkills({ builtIns: true }), {
        wrapper: ({ children }) => (
          <SWRConfig value={{ provider: () => new Map() }}>
            {children}
          </SWRConfig>
        ),
      });
      const { onInputFocus } = result.current;
      await act(async () => {
        response.resolve(new Response(JSON.stringify([])));
      });
      expect(fetchSpy).toHaveBeenCalledTimes(1);
      expect(result.current.onInputFocus).toBe(onInputFocus);
    } finally {
      fetchSpy.mockRestore();
    }
  });

  test("fetches the chat skills again on a window focus at most once a minute", async () => {
    mockChatSkills = null;
    const fetchSpy = jest
      .spyOn(global, "fetch")
      .mockImplementation(async () => new Response(JSON.stringify([])));
    try {
      renderHook(() => useChatSkills({ builtIns: true }), {
        wrapper: ({ children }) => (
          <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>
            {children}
          </SWRConfig>
        ),
      });
      await waitFor(() => expect(fetchSpy).toHaveBeenCalledTimes(1));
      const focusWindow = () =>
        act(async () => {
          window.dispatchEvent(new Event("focus"));
          // SWR handles the focus in a timeout.
          await new Promise((resolve) => setTimeout(resolve, 0));
        });
      const mountedAt = Date.now();
      const nowSpy = jest.spyOn(Date, "now");

      // A focus within a minute of the first fetch does not fetch.
      nowSpy.mockReturnValue(mountedAt + 59_000);
      await focusWindow();
      expect(fetchSpy).toHaveBeenCalledTimes(1);

      nowSpy.mockReturnValue(mountedAt + 61_000);
      await focusWindow();
      await waitFor(() => expect(fetchSpy).toHaveBeenCalledTimes(2));

      nowSpy.mockReturnValue(mountedAt + 62_000);
      await focusWindow();
      expect(fetchSpy).toHaveBeenCalledTimes(2);
    } finally {
      jest.restoreAllMocks();
    }
  });

  test("a row shows the skill's short description when it has one", async () => {
    mockChatSkills = null;
    const skills: ChatSkill[] = [
      {
        name: "code-review",
        source: null,
        description: "Review code for bugs, style and missing tests",
        short_description: "Review code",
        version_id: "v1",
        path: "",
        built_in_skill_id: null,
        plugin_id: null,
      },
      {
        name: "commit-message",
        source: null,
        description: "Write a commit message",
        short_description: null,
        version_id: "v2",
        path: "",
        built_in_skill_id: null,
        plugin_id: null,
      },
    ];
    const fetchSpy = jest
      .spyOn(global, "fetch")
      .mockImplementation(async () => new Response(JSON.stringify(skills)));
    try {
      render(<Composer />);
      const user = setupUser();
      await user.type(screen.getByRole("textbox"), "use /co");

      const shortRow = await screen.findByTestId(
        "skill-picker-row-code-review"
      );
      expect(shortRow).toHaveTextContent("Review code");
      expect(shortRow).not.toHaveTextContent("missing tests");
      expect(
        screen.getByTestId("skill-picker-row-commit-message")
      ).toHaveTextContent("Write a commit message");
    } finally {
      fetchSpy.mockRestore();
    }
  });

  test("a row shows the source of a name with a source prefix", async () => {
    mockChatSkills = null;
    const skills: ChatSkill[] = [
      {
        name: "acme:review-kit:review",
        source: "Acme",
        description: "Review code",
        short_description: null,
        version_id: "v1",
        path: "",
        built_in_skill_id: null,
        plugin_id: "p1",
      },
      {
        name: "review-kit:plan",
        source: null,
        description: "Plan work",
        short_description: null,
        version_id: "v2",
        path: "",
        built_in_skill_id: null,
        plugin_id: "p2",
      },
    ];
    const fetchSpy = jest
      .spyOn(global, "fetch")
      .mockImplementation(async () => new Response(JSON.stringify(skills)));
    try {
      render(<Composer />);
      const user = setupUser();
      await user.type(screen.getByRole("textbox"), "use /");

      expect(
        await screen.findByTestId("skill-picker-row-acme:review-kit:review")
      ).toHaveTextContent("Acme");
      expect(
        screen.getByTestId("skill-picker-row-review-kit:plan")
      ).toHaveTextContent(/^\/review-kit:planPlan work$/);
    } finally {
      fetchSpy.mockRestore();
    }
  });

  test.each([
    [false, true],
    [true, false],
  ])(
    "with incognito %s, the picker offers built-ins: %s",
    async (incognito, offersBuiltIns) => {
      mockChatSkills = null;
      mockIncognitoEnabled = incognito;
      const skills: ChatSkill[] = [
        {
          name: "onyx:pptx",
          source: null,
          description: "Make decks",
          short_description: null,
          version_id: "b1",
          path: "",
          built_in_skill_id: "pptx",
          plugin_id: null,
        },
        {
          name: "plan",
          source: null,
          description: "Plan work",
          short_description: null,
          version_id: "v1",
          path: "",
          built_in_skill_id: null,
          plugin_id: null,
        },
      ];
      const fetchSpy = jest
        .spyOn(global, "fetch")
        .mockImplementation(async () => new Response(JSON.stringify(skills)));
      try {
        render(<Composer />);
        const user = setupUser();
        await user.type(screen.getByRole("textbox"), "use /p");

        await screen.findByTestId("skill-picker-row-plan");
        if (offersBuiltIns) {
          expect(
            screen.getByTestId("skill-picker-row-onyx:pptx")
          ).toBeVisible();
        } else {
          expect(screen.queryByTestId("skill-picker-row-onyx:pptx")).toBeNull();
        }
      } finally {
        fetchSpy.mockRestore();
      }
    }
  );

  test("at the mention limit, it offers only the skills already picked", async () => {
    const names = Array.from(
      { length: MAX_MENTIONS_PER_MESSAGE + 1 },
      (_, index) => `skill-${String(index).padStart(2, "0")}`
    );
    mockChatSkills = {
      ...NO_SKILLS,
      skills: names.map((name) => ({
        kind: "skill",
        name,
        description: name,
        path: "",
      })),
    };
    const picked = names.slice(0, MAX_MENTIONS_PER_MESSAGE);
    const inputBarRef = createRef<AppInputBarHandle>();
    render(<Composer inputBarRef={inputBarRef} />);
    act(() =>
      inputBarRef.current?.restore({
        message: picked.map((name) => `/${name}`).join(" "),
        mentions: picked.map((name) => ({ type: "skill", name })),
        files: [],
      })
    );
    expect(skillTiles()).toHaveLength(MAX_MENTIONS_PER_MESSAGE);

    const user = setupUser();
    await user.keyboard(" /skill-");
    await screen.findByTestId("skill-picker-row-skill-00");
    expect(screen.queryByTestId("skill-picker-row-skill-20")).toBeNull();
    await user.keyboard("2");
    expect(screen.queryByTestId("skill-picker-popover")).toBeNull();
  });

  /** Clicks the input's text with the caret before character `offset`.
   * user-event ignores a pointer offset in a contentEditable. */
  function clickAt(offset: number) {
    const input = screen.getByRole("textbox");
    const text = input.firstChild;
    if (!(text instanceof Text)) throw new Error("Expected one text node");
    fireEvent.mouseDown(input);
    window.getSelection()?.collapse(text, offset);
    fireEvent.mouseUp(input);
  }

  test("a click inside a word that matches nothing does not open it", async () => {
    render(<Composer />);
    const user = setupUser();
    await user.type(screen.getByRole("textbox"), "/codebar");
    expect(screen.queryByTestId("skill-picker-popover")).toBeNull();

    await user.click(document.body);
    clickAt("/code".length);
    expect(screen.queryByTestId("skill-picker-popover")).toBeNull();
  });

  test("the query is the whole word around the caret", async () => {
    const onSubmit = jest.fn();
    render(<Composer onSubmit={onSubmit} />);
    const user = setupUser();
    await user.type(screen.getByRole("textbox"), "/codebar");
    clickAt("/code".length);

    // `/cod|bar` searches for `codbar`, which matches nothing.
    await user.keyboard("{Backspace}");
    expect(screen.queryByTestId("skill-picker-popover")).toBeNull();
    await user.keyboard("{Enter}");
    expect(skillTiles()).toHaveLength(0);
    expect(onSubmit).toHaveBeenCalledWith({
      message: "/codbar",
      mentions: [],
    });
  });

  test("deleting the rest of a word opens it on the match", async () => {
    render(<Composer />);
    const user = setupUser();
    await user.type(screen.getByRole("textbox"), "/codebar");
    await user.keyboard("{Backspace}{Backspace}{Backspace}");
    expect(await screen.findByTestId("skill-picker-popover")).toHaveTextContent(
      "/code-review"
    );
  });

  test("a caret move closes it and does not change its query", async () => {
    render(<Composer />);
    const user = setupUser();
    await user.type(screen.getByRole("textbox"), "/code");
    await screen.findByTestId("skill-picker-popover");

    await user.keyboard("{ArrowLeft}");
    expect(screen.queryByTestId("skill-picker-popover")).toBeNull();
    await user.keyboard("{ArrowRight}");
    expect(screen.queryByTestId("skill-picker-popover")).toBeNull();
  });

  test("a caret move without key or mouse events closes it", async () => {
    render(<Composer />);
    const user = setupUser();
    await user.type(screen.getByRole("textbox"), "/code");
    await screen.findByTestId("skill-picker-popover");
    // The `selectionchange` that follows the input keeps it open.
    await act(() => new Promise((resolve) => setTimeout(resolve, 0)));
    expect(screen.getByTestId("skill-picker-popover")).toBeVisible();

    const text = screen.getByRole("textbox").firstChild;
    if (!(text instanceof Text)) throw new Error("Expected one text node");
    act(() => window.getSelection()?.collapse(text, 1));
    await waitFor(() =>
      expect(screen.queryByTestId("skill-picker-popover")).toBeNull()
    );
  });

  test("Esc hides it until its `/` is deleted", async () => {
    render(<Composer />);
    const user = setupUser();
    await user.type(screen.getByRole("textbox"), "/co");
    await screen.findByTestId("skill-picker-popover");

    await user.keyboard("{Escape}d");
    expect(screen.queryByTestId("skill-picker-popover")).toBeNull();
    await user.keyboard("{Backspace}{Backspace}{Backspace}{Backspace}/co");
    expect(await screen.findByTestId("skill-picker-popover")).toBeVisible();
  });

  test("a click in the input closes it without hiding the word", async () => {
    render(<Composer />);
    const user = setupUser();
    const input = screen.getByRole("textbox");
    await user.type(input, "/cod");
    await screen.findByTestId("skill-picker-popover");
    // The menu listens for outside pointer downs after it opens.
    await act(() => new Promise((resolve) => setTimeout(resolve, 0)));

    fireEvent.pointerDown(input);
    expect(screen.queryByTestId("skill-picker-popover")).toBeNull();
    await user.keyboard("e");
    expect(await screen.findByTestId("skill-picker-popover")).toBeVisible();
  });

  test("stays closed after an outside click when the skills change", async () => {
    const { rerender } = render(<Composer />);
    const user = setupUser();
    await user.type(screen.getByRole("textbox"), "use /co");
    await screen.findByTestId("skill-picker-popover");
    // The menu listens for outside pointer downs after it opens.
    await act(() => new Promise((resolve) => setTimeout(resolve, 0)));

    fireEvent.pointerDown(document.body);
    expect(screen.queryByTestId("skill-picker-popover")).toBeNull();
    mockChatSkills = { ...NO_SKILLS, ...mockChatSkills };
    rerender(<Composer />);
    await act(async () => {});
    expect(screen.queryByTestId("skill-picker-popover")).toBeNull();
  });

  test("a pick by Enter replaces the whole word around the caret", async () => {
    const onSubmit = jest.fn();
    render(<Composer onSubmit={onSubmit} />);
    const user = setupUser();
    await user.type(screen.getByRole("textbox"), "use /cde");
    clickAt("use /c".length);
    await user.keyboard("o");
    expect(await screen.findByTestId("skill-picker-popover")).toBeVisible();

    await user.keyboard("{Enter}");
    expect(skillTiles()).toHaveLength(1);
    expect(screen.getByRole("textbox")).toHaveTextContent(/^use code-review$/);
    await user.keyboard("now{Enter}");
    expect(onSubmit).toHaveBeenCalledWith({
      message: "use /code-review now",
      mentions: [{ type: "skill", name: "code-review", index: 4 }],
    });
  });

  test("a link replaces an attachment-only draft and keeps what the user attached later", async () => {
    mockLibraryItems = [libraryChild("folder", "d-1", "Plans")];
    mockProjectsContext.currentMessageFiles = [projectFile("draft-file")];
    mockChatSkills = NO_SKILLS;
    const { rerender } = render(<Composer />);
    await setupUser().type(screen.getByRole("textbox"), "@plans");
    fireEvent.mouseDown(await screen.findByTestId("library-picker-row-d-1"));
    await screen.findByText("Plans");
    mockProjectsContext.setCurrentMessageFiles.mockClear();

    rerender(<Composer initialContent={{ message: "", mentions: [DUCK] }} />);

    expect(await screen.findByText("Duck.pptx")).toBeInTheDocument();
    expect(screen.queryByText("Plans")).toBeNull();
    const update =
      mockProjectsContext.setCurrentMessageFiles.mock.lastCall?.[0];
    expect(
      update([projectFile("draft-file"), projectFile("later-file")])
    ).toEqual([projectFile("later-file")]);
    mockLibraryItems = [];
  });

  test("Search mode opens no `@` menu and sends no hidden Library file", async () => {
    mockLibraryItems = [libraryChild("folder", "d-1", "Plans")];
    const onSubmit = jest.fn();
    const { rerender } = render(<Composer onSubmit={onSubmit} />);
    const user = setupUser();
    const input = screen.getByRole("textbox");
    await user.type(input, "@plans");
    fireEvent.mouseDown(await screen.findByTestId("library-picker-row-d-1"));
    await screen.findByText("Plans");

    mockSearchResults = true;
    rerender(<Composer onSubmit={onSubmit} />);
    await user.type(input, "q @plans");
    expect(screen.queryByTestId("library-picker-row-d-1")).toBeNull();
    await user.type(input, "{Enter}");

    expect(onSubmit).toHaveBeenCalledWith({
      message: "q @plans",
      mentions: [],
    });
    mockLibraryItems = [];
  });

  test("a pointer over a row highlights that row", async () => {
    mockLibraryItems = [
      libraryChild("file", "f-1", "Plan a.md"),
      libraryChild("file", "f-2", "Plan b.md"),
    ];
    const scrollIntoView = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = jest.fn();
    render(<Composer />);
    await setupUser().type(screen.getByRole("textbox"), "@plan");
    const second = await screen.findByTestId("library-picker-row-f-2");
    fireEvent.mouseOver(second);
    fireEvent.keyDown(document, { key: "Enter" });
    expect(await screen.findByRole("button", { name: "Remove" })).toBeVisible();
    expect(screen.getByText("Plan b.md")).toBeInTheDocument();
    expect(screen.queryByText("Plan a.md")).toBeNull();
    Element.prototype.scrollIntoView = scrollIntoView;
    mockLibraryItems = [];
  });

  test("the arrow keys reach Manage skills, and Enter opens the Skills tab", async () => {
    render(<Composer />);
    const user = setupUser();
    await user.type(screen.getByRole("textbox"), "use /co");
    expect(await screen.findByTestId("skill-picker-popover")).toBeVisible();

    await user.keyboard("{ArrowUp}{Enter}");
    expect(window.location.pathname).toBe("/app/customize/skills");
    expect(skillTiles()).toHaveLength(0);
  });

  test("Enter sends a message that starts with /", async () => {
    const onSubmit = jest.fn();
    render(<Composer onSubmit={onSubmit} />);

    await setupUser().type(screen.getByRole("textbox"), "/help{Enter}");

    expect(onSubmit).toHaveBeenCalledWith({ message: "/help", mentions: [] });
  });

  test("offers connected integrations, and a pick sends the integration", async () => {
    mockIntegrations = [
      makeMemberIntegration({
        id: 7,
        name: "Google Calendar",
        status: {
          state: "connected",
          reason: null,
          uses_organization_connection: false,
        },
      }),
      makeMemberIntegration({ id: 8, name: "Calendly" }),
    ];
    const onSubmit = jest.fn();
    render(<Composer onSubmit={onSubmit} />);
    const user = setupUser();

    await user.type(screen.getByRole("textbox"), "use /cal");
    expect(
      await screen.findByTestId("integration-picker-row-7")
    ).toHaveTextContent("/Google Calendar");
    expect(screen.queryByTestId("integration-picker-row-8")).toBeNull();
    await user.keyboard("{Enter}");
    expect(
      screen
        .getByRole("textbox")
        .querySelectorAll('[data-mention-type="integration"]')
    ).toHaveLength(1);
    await user.type(screen.getByRole("textbox"), "now{Enter}");

    expect(onSubmit).toHaveBeenCalledWith({
      message: "use /Google Calendar now",
      mentions: [
        {
          type: "integration",
          integration_id: 7,
          name: "Google Calendar",
          index: 4,
        },
      ],
    });
  });

  test("an Integrations menu pick keeps a paste tile and respects the limit", async () => {
    const calendar = makeMemberIntegration({
      id: 7,
      name: "Google Calendar",
      status: {
        state: "connected",
        reason: null,
        uses_organization_connection: false,
      },
    });
    const onSubmit = jest.fn();
    render(<Composer onSubmit={onSubmit} />);
    const user = setupUser();
    const textbox = screen.getByRole("textbox");
    await user.click(textbox);
    const large = "line 1\nline 2\nline 3\nline 4";
    await user.paste(large);

    act(() => mockOnPickIntegration!(calendar));

    expect(textbox.querySelectorAll("[data-rich-tile]")).toHaveLength(2);
    expect(
      textbox.querySelector('[data-mention-type="integration"]')
    ).not.toBeNull();
    await user.keyboard("{Enter}");
    expect(onSubmit).toHaveBeenCalledWith({
      message: `${large} /Google Calendar`,
      mentions: [
        {
          type: "integration",
          integration_id: 7,
          name: "Google Calendar",
          index: large.length + 1,
        },
      ],
    });
  });

  test("an Integrations menu pick adds no new mention past the limit", () => {
    render(<Composer />);
    const integration = (id: number) =>
      makeMemberIntegration({
        id,
        name: `App ${id}`,
        status: {
          state: "connected",
          reason: null,
          uses_organization_connection: false,
        },
      });
    const mentionTiles = () =>
      screen.getByRole("textbox").querySelectorAll("[data-mention-type]");
    for (let id = 1; id <= MAX_MENTIONS_PER_MESSAGE; id++)
      act(() => mockOnPickIntegration!(integration(id)));
    expect(mentionTiles()).toHaveLength(MAX_MENTIONS_PER_MESSAGE);

    act(() =>
      mockOnPickIntegration!(integration(MAX_MENTIONS_PER_MESSAGE + 1))
    );
    expect(mentionTiles()).toHaveLength(MAX_MENTIONS_PER_MESSAGE);
    // One already picked can still be added again.
    act(() => mockOnPickIntegration!(integration(1)));
    expect(mentionTiles()).toHaveLength(MAX_MENTIONS_PER_MESSAGE + 1);
  });

  test("a pick becomes a tile that sends its skill with the message", async () => {
    const onSubmit = jest.fn();
    render(<Composer onSubmit={onSubmit} />);
    const user = setupUser();

    await pickCodeReview(user);
    expect(skillTiles()).toHaveLength(1);
    await user.type(screen.getByRole("textbox"), "now{Enter}");

    expect(onSubmit).toHaveBeenCalledWith({
      message: "use /code-review now",
      mentions: [{ type: "skill", name: "code-review", index: 4 }],
    });
  });

  test("an IME Enter does not pick", async () => {
    render(<Composer />);
    const user = setupUser();
    await user.type(screen.getByRole("textbox"), "use /co");
    await screen.findByTestId("skill-picker-popover");

    act(() => {
      document.dispatchEvent(
        new KeyboardEvent("keydown", { key: "Enter", isComposing: true })
      );
    });
    expect(skillTiles()).toHaveLength(0);
    expect(screen.getByTestId("skill-picker-popover")).toBeVisible();
  });

  test("the caret after a tile does not reopen the picker on its text", async () => {
    render(<Composer />);
    const user = setupUser();

    await pickCodeReview(user);
    await user.type(screen.getByRole("textbox"), "{Backspace}");
    expect(screen.queryByTestId("skill-picker-popover")).toBeNull();
  });

  test("undoing a tile's removal restores its skill", async () => {
    const onSubmit = jest.fn();
    render(<Composer onSubmit={onSubmit} />);
    const user = setupUser();
    await pickCodeReview(user);

    const remove = screen
      .getByRole("textbox")
      .querySelector("[data-rich-tile-remove]");
    if (!remove) throw new Error("The tile has no remove button");
    await user.pointer({ keys: "[MouseLeft>]", target: remove });
    expect(skillTiles()).toHaveLength(0);

    await user.keyboard("{Control>}z{/Control}");
    expect(skillTiles()).toHaveLength(1);
    await user.type(screen.getByRole("textbox"), "{Enter}");
    expect(onSubmit).toHaveBeenCalledWith({
      message: "use /code-review",
      mentions: [{ type: "skill", name: "code-review", index: 4 }],
    });
  });

  test("cut and pasted mention text is not a pick", async () => {
    const onSubmit = jest.fn();
    render(<Composer onSubmit={onSubmit} />);
    const user = setupUser();
    await pickCodeReview(user);
    const input = screen.getByRole("textbox");

    window.getSelection()!.selectAllChildren(input);
    let cutText = "";
    fireEvent.cut(input, {
      clipboardData: {
        setData: (_type: string, text: string) => (cutText = text),
      },
    });
    expect(cutText).toBe("use /code-review ");
    expect(input).toHaveTextContent(/^$/);
    await user.paste(cutText);
    expect(input).toHaveTextContent("use /code-review");
    expect(skillTiles()).toHaveLength(0);

    await user.type(input, "now{Enter}");
    expect(onSubmit).toHaveBeenCalledWith({
      message: "use /code-review now",
      mentions: [],
    });
  });

  test("a restored draft keeps its picks as tiles", async () => {
    jest.useFakeTimers();
    try {
      const user = setupUser({ advanceTimers: jest.advanceTimersByTime });
      const { unmount } = render(<Composer />);
      await pickCodeReview(user);
      // The draft saves after a delay.
      act(() => jest.advanceTimersByTime(300));
      unmount();

      const onSubmit = jest.fn();
      render(<Composer onSubmit={onSubmit} />);
      expect(screen.getByRole("textbox")).toHaveTextContent("use code-review");
      expect(skillTiles()).toHaveLength(1);
      await user.type(screen.getByRole("textbox"), "now{Enter}");

      expect(onSubmit).toHaveBeenCalledWith({
        message: "use /code-review now",
        mentions: [{ type: "skill", name: "code-review", index: 4 }],
      });
    } finally {
      jest.useRealTimers();
    }
  });

  /** Puts the caret before character `offset` of the input's first text
   * node. */
  function caretAt(offset: number) {
    const text = screen.getByRole("textbox").firstChild;
    if (!(text instanceof Text)) throw new Error("Expected a text node first");
    act(() => window.getSelection()?.collapse(text, offset));
  }

  // Each composition is sent, then saved as a draft and restored, then put
  // back after a failed send; every time the tiles stay where they were.
  test.each<
    [
      string,
      (user: ReturnType<typeof setupUser>) => Promise<void>,
      ComposedMessage,
    ]
  >([
    [
      "a tile with `(` before it and a word typed against it",
      async (user) => {
        await pickCodeReview(user);
        await user.type(screen.getByRole("textbox"), "{Backspace}now)");
        caretAt("use ".length);
        await user.keyboard("(");
      },
      {
        message: "use (/code-reviewnow)",
        mentions: [{ type: "skill", name: "code-review", index: 5 }],
      },
    ],
    [
      "typed `/name` text beside a tile of the same skill",
      async (user) => {
        await user.paste("/code-review vs ");
        await pickCodeReview(user);
      },
      {
        message: "/code-review vs use /code-review",
        mentions: [{ type: "skill", name: "code-review", index: 20 }],
      },
    ],
  ])(
    "%s survives the draft and a failed send",
    async (_name, compose, expected) => {
      jest.useFakeTimers();
      try {
        const user = setupUser({ advanceTimers: jest.advanceTimersByTime });
        const first = render(<Composer />);
        await compose(user);
        expect(skillTiles()).toHaveLength(expected.mentions.length);
        // The draft saves after a delay.
        act(() => jest.advanceTimersByTime(300));
        first.unmount();

        const inputBarRef = createRef<AppInputBarHandle>();
        const onSubmit = jest.fn(() => inputBarRef.current?.reset());
        render(<Composer inputBarRef={inputBarRef} onSubmit={onSubmit} />);
        expect(skillTiles()).toHaveLength(expected.mentions.length);
        await user.type(screen.getByRole("textbox"), "{Enter}");
        expect(onSubmit).toHaveBeenLastCalledWith(expected);

        act(() => inputBarRef.current?.restore({ ...expected, files: [] }));
        expect(skillTiles()).toHaveLength(expected.mentions.length);
        await user.type(screen.getByRole("textbox"), "{Enter}");
        expect(onSubmit).toHaveBeenCalledTimes(2);
        expect(onSubmit).toHaveBeenLastCalledWith(expected);
      } finally {
        jest.useRealTimers();
      }
    }
  );

  test("voice input keeps the tiles, and its auto-send sends them", async () => {
    mockSttEnabled = true;
    const onSubmit = jest.fn();
    render(<Composer onSubmit={onSubmit} />);
    await pickCodeReview(setupUser());

    const microphone = mockMicrophone;
    if (!microphone) throw new Error("The microphone button did not render");
    act(() => microphone.onTranscription("use /code-review  please"));
    expect(screen.getByRole("textbox")).toHaveTextContent(
      "use code-review please"
    );
    expect(skillTiles()).toHaveLength(1);

    act(() => microphone.onAutoSend?.("use /code-review  please now"));
    expect(onSubmit).toHaveBeenCalledWith({
      message: "use /code-review  please now",
      mentions: [{ type: "skill", name: "code-review", index: 4 }],
    });
  });

  test("voice auto-send drops a mention whose tile the transcript removed", async () => {
    mockSttEnabled = true;
    const onSubmit = jest.fn();
    render(<Composer onSubmit={onSubmit} />);
    await pickCodeReview(setupUser());

    const microphone = mockMicrophone;
    if (!microphone) throw new Error("The microphone button did not render");
    act(() => microphone.onAutoSend?.("review this please"));
    expect(onSubmit).toHaveBeenCalledWith({
      message: "review this please",
      mentions: [],
    });
  });
});

// A locked composer's tooltip opens on focus, which the user did not ask for.
test("a locked composer takes no focus on mount or from the page", () => {
  const inputBarRef = createRef<AppInputBarHandle>();
  render(<Composer inputBarRef={inputBarRef} disabled />);
  expect(screen.getByRole("textbox")).not.toHaveFocus();
  act(() => inputBarRef.current?.focus());
  expect(screen.getByRole("textbox")).not.toHaveFocus();
});

// A shared chat's locked composer mounts beside the kept-alive chat page, so
// it must leave that page's attachments and draft as they are.
test("a locked composer is masked and inert, and writes no files or drafts", () => {
  const key = draftKey("chat", ":test-user:chat-a");
  const draft = JSON.stringify({
    message: "owner draft",
    mentions: [],
    files: [projectFile("draft-file")],
  });
  localStorage.setItem(key, draft);
  mockChatId = "chat-a";
  mockProjectsContext.currentMessageFiles = [projectFile("owner-file")];
  const { rerender } = render(<Composer disabled />);

  const textbox = screen.getByRole("textbox");
  expect(textbox.closest("[inert]")).toHaveAttribute("data-locked");
  expect(textbox).toHaveAttribute("contenteditable", "false");
  expect(textbox).toBeEmptyDOMElement();
  expect(screen.queryByText("owner-file.txt")).toBeNull();

  mockChatId = "chat-b";
  rerender(<Composer disabled />);
  act(() => window.dispatchEvent(new Event("pagehide")));

  expect(mockProjectsContext.setCurrentMessageFiles).not.toHaveBeenCalled();
  expect(localStorage.getItem(key)).toBe(draft);
  expect(
    localStorage.getItem(draftKey("chat", ":test-user:chat-b"))
  ).toBeNull();
});

// The disabled region carries the not-allowed cursor and the tooltip.
test("a locked composer with a reason shows it on hover", async () => {
  render(<Composer disabled lockedTooltip="Only the owner can send." />);
  const region = screen.getByRole("textbox").closest("[data-opal-disabled]");
  if (!(region instanceof HTMLElement)) throw new Error("no disabled region");
  await setupUser().hover(region);
  expect(await screen.findByRole("tooltip")).toHaveTextContent(
    "Only the owner can send."
  );
});

test("an unlocked composer has no mask", () => {
  render(<Composer />);
  expect(screen.getByRole("textbox").closest("[data-locked]")).toBeNull();
  expect(screen.getByRole("textbox").closest("[inert]")).toBeNull();
});

describe("the playground's read-only week", () => {
  beforeEach(() => {
    mockSettings = {
      appName: "Onyx",
      is_playground: true,
      application_status: "read_only",
    };
  });

  test("an admin reads why the composer is locked and the way to sales", async () => {
    mockHandoff = panelHandoff(jest.fn());
    render(<Composer disabled />);

    expect(screen.getByRole("textbox")).toHaveAttribute(
      "data-placeholder",
      "Read-only"
    );
    await setupUser().hover(screen.getByRole("textbox"));
    expect(await screen.findByRole("tooltip")).toHaveTextContent(
      "The playground is read-only: its trial has ended. Talk to sales."
    );
  });

  test("a member is sent to their admin", async () => {
    mockHandoff = ASK_ADMIN_HANDOFF;
    render(<Composer disabled />);

    await setupUser().hover(screen.getByRole("textbox"));
    expect(await screen.findByRole("tooltip")).toHaveTextContent(
      "The playground is read-only: its trial has ended. Contact your admin."
    );
  });
});

test.each([
  [false, true],
  [true, false],
])(
  "Manage Actions shows only for a signed-in user (anonymous %s)",
  (anonymous, shown) => {
    mockUser = {
      id: "test-user",
      preferences: {},
      is_anonymous_user: anonymous,
    };
    render(<Composer />);
    expect(screen.queryByTestId("tools-popover") !== null).toBe(shown);
  }
);

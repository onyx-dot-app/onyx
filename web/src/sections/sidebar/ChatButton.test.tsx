import {
  act,
  fireEvent,
  render,
  screen,
  setupUser,
  waitFor,
} from "@tests/setup/test-utils";
import { ChatSessionSharedStatus, type ChatSession } from "@/app/app/types";
import { useUnseenRuns } from "@/lib/chat/runStatus";
import ChatButton from "@/sections/sidebar/ChatButton";
import { takeRecentChatShortcutTarget } from "@/lib/shortcuts/utils";
import { ChatDragProvider } from "@/lib/sidebar/chatDrag";
import { toast } from "@opal/layouts";

const mockRename = jest.fn();
const mockRefresh = jest.fn();
const mockFetchProjects = jest.fn();
const mockSetPinned = jest.fn();
let mockPinnedChatSessions: ChatSession[] = [];

jest.mock("@/app/app/services/lib", () => ({
  deleteChatSession: jest.fn(),
  renameChatSession: (...args: unknown[]) => mockRename(...args),
}));

const mockPrefetchChatPage = jest.fn();
jest.mock("@/lib/chat/prefetch", () => ({
  prefetchChatPage: (...args: unknown[]) => mockPrefetchChatPage(...args),
}));

jest.mock("@/hooks/useChatSessions", () => ({
  __esModule: true,
  default: () => ({
    refreshChatSessions: mockRefresh,
    removeSession: jest.fn(),
    pinnedChatSessions: mockPinnedChatSessions,
    setChatSessionPinned: mockSetPinned,
  }),
}));

jest.mock("@/lib/projects/providers", () => ({
  useProjectsContext: () => ({
    refreshCurrentProjectDetails: jest.fn(),
    projects: [],
    fetchProjects: mockFetchProjects,
    currentProjectId: null,
    createProject: jest.fn(),
  }),
}));

jest.mock("@/lib/navigation/hooks", () => ({
  useAppPosition: () => ({
    isChat: () => false,
    chat: () => null,
    linkToChat: () => ({ href: "/app?chatId=chat-1", onClick: jest.fn() }),
  }),
}));

jest.mock("@/lib/agents/hooks", () => ({
  usePinChatAgent: () => jest.fn(),
}));

jest.mock("@/lib/chat/hooks", () => ({
  ...jest.requireActual("@/lib/chat/hooks"),
  useChatExportMenu: () => ({
    exportMenuItem: {
      kind: "action",
      id: "export",
      title: "Export",
      onSelect: jest.fn(),
    },
  }),
}));

jest.mock("@/sections/modals/ShareChatSessionModal", () => ({
  __esModule: true,
  default: () => null,
}));

jest.mock("@/lib/agents/components", () => ({
  MoveCustomAgentChatModal: () => null,
}));

const chatSession: ChatSession = {
  id: "chat-1",
  name: "Quarterly plan",
  persona_id: 0,
  time_created: new Date(Date.now() - 2 * 3_600_000 - 5 * 60_000).toISOString(),
  time_updated: new Date(Date.now() - 2 * 3_600_000 - 5 * 60_000).toISOString(),
  shared_status: ChatSessionSharedStatus.Private,
  project_id: null,
  current_alternate_model: "",
  current_temperature_override: null,
  current_reasoning_effort_override: null,
};

beforeEach(() => {
  jest.clearAllMocks();
  mockRename.mockResolvedValue({ ok: true });
  mockRefresh.mockResolvedValue(undefined);
  mockSetPinned.mockResolvedValue(undefined);
  mockPinnedChatSessions = [];
  useUnseenRuns.getState().clearAll();
});

function openContextMenu() {
  render(<ChatButton chatSession={chatSession} />);
  fireEvent.contextMenu(screen.getByTestId("ChatButton"), {
    clientX: 40,
    clientY: 60,
  });
}

test("the row shows no time", () => {
  render(<ChatButton chatSession={chatSession} />);
  expect(screen.queryByText("2h")).toBeNull();
});

test("right-click opens the row menu", async () => {
  openContextMenu();
  expect(
    await screen.findByRole("menuitem", { name: "Rename" })
  ).toBeInTheDocument();
  expect(
    screen.getByRole("menuitem", { name: "Regenerate Title" })
  ).toBeInTheDocument();
});

test("Pin is the first item of the menu and pins the chat", async () => {
  openContextMenu();
  const pin = await screen.findByRole("menuitem", { name: "Pin" });
  expect(screen.getAllByRole("menuitem")[0]).toBe(pin);
  expect(screen.queryByRole("menuitem", { name: "Unpin" })).toBeNull();

  fireEvent.click(pin);
  await waitFor(() =>
    expect(mockSetPinned).toHaveBeenCalledWith(chatSession, true)
  );
});

test("a pinned chat has Unpin first, which removes the pin", async () => {
  mockPinnedChatSessions = [chatSession];
  openContextMenu();
  const unpin = await screen.findByRole("menuitem", { name: "Unpin" });
  expect(screen.getAllByRole("menuitem")[0]).toBe(unpin);
  expect(screen.queryByRole("menuitem", { name: "Pin" })).toBeNull();

  fireEvent.click(unpin);
  await waitFor(() =>
    expect(mockSetPinned).toHaveBeenCalledWith(chatSession, false)
  );
});

test("a pin that the server refuses tells the user", async () => {
  const logged = jest.spyOn(console, "error").mockImplementation(() => {});
  const toastError = jest.spyOn(toast, "error");
  mockSetPinned.mockRejectedValue(new Error("refused"));
  openContextMenu();
  fireEvent.click(await screen.findByRole("menuitem", { name: "Pin" }));
  await waitFor(() => expect(toastError).toHaveBeenCalledWith("Could not pin"));
  expect(logged).toHaveBeenCalled();
  logged.mockRestore();
  toastError.mockRestore();
});

test("Mark as Unread marks the session, then reads Mark as Read", async () => {
  openContextMenu();
  fireEvent.click(
    await screen.findByRole("menuitem", { name: "Mark as Unread" })
  );
  expect(useUnseenRuns.getState().unseen.get("chat-1")).toBe("done");

  fireEvent.contextMenu(screen.getByTestId("ChatButton"));
  fireEvent.click(
    await screen.findByRole("menuitem", { name: "Mark as Read" })
  );
  expect(useUnseenRuns.getState().unseen.has("chat-1")).toBe(false);
});

test("Regenerate Title asks the server for a new name", async () => {
  openContextMenu();
  fireEvent.click(
    await screen.findByRole("menuitem", { name: "Regenerate Title" })
  );
  await waitFor(() =>
    expect(mockRename).toHaveBeenCalledWith("chat-1", null, true)
  );
  await waitFor(() => expect(mockRefresh).toHaveBeenCalled());
});

test("double-click on the row starts the rename", () => {
  render(<ChatButton chatSession={chatSession} />);
  fireEvent.doubleClick(screen.getByTestId("ChatButton"));
  expect(screen.getByRole("textbox")).toBeInTheDocument();
});

test("double-click keeps the opened chat from taking focus off the rename", () => {
  render(<ChatButton chatSession={chatSession} />);
  fireEvent.doubleClick(screen.getByTestId("ChatButton"));
  expect(takeRecentChatShortcutTarget("chat-1")).toBe(true);
});

test("the menu opened from the row takes focus on its trigger", async () => {
  openContextMenu();
  await screen.findByRole("menuitem", { name: "Rename" });
  expect(screen.getByRole("button", { name: "Chat options" })).toHaveFocus();
});

test("the row menu shows every item without a scroll cap", async () => {
  openContextMenu();
  await screen.findByRole("menuitem", { name: "Delete" });
  expect(screen.getByRole("menu")).not.toHaveClass("max-h-60");
});

test("a row whose move is pending disables its membership actions", async () => {
  render(
    <ChatDragProvider
      overId={null}
      value={{
        drag: null,
        moves: [
          {
            id: 1,
            chat: chatSession,
            from: "recents",
            to: "project-1",
            until: Date.now() + 3000,
          },
        ],
      }}
    >
      <ChatButton chatSession={chatSession} />
    </ChatDragProvider>
  );
  fireEvent.contextMenu(screen.getByTestId("ChatButton"));
  expect(
    await screen.findByRole("menuitem", { name: "Delete" })
  ).toHaveAttribute("aria-disabled", "true");
  expect(
    screen.getByRole("menuitem", { name: "Move to Project" })
  ).toHaveAttribute("aria-disabled", "true");
  expect(screen.getByRole("menuitem", { name: "Rename" })).not.toHaveAttribute(
    "aria-disabled",
    "true"
  );
});

test("hovering a row shows no tooltip", async () => {
  jest.useFakeTimers();
  try {
    render(<ChatButton chatSession={chatSession} />);
    const user = setupUser({ advanceTimers: jest.advanceTimersByTime });
    await user.hover(screen.getByRole("link", { name: "Quarterly plan" }));
    act(() => {
      jest.advanceTimersByTime(2000);
    });
    expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();
  } finally {
    jest.useRealTimers();
  }
});

test("a pointer that rests on a row requests its chat", async () => {
  jest.useFakeTimers();
  try {
    render(<ChatButton chatSession={chatSession} />);
    const user = setupUser({ advanceTimers: jest.advanceTimersByTime });
    await user.hover(screen.getByRole("link", { name: "Quarterly plan" }));
    expect(mockPrefetchChatPage).not.toHaveBeenCalled();
    act(() => {
      jest.advanceTimersByTime(100);
    });
    expect(mockPrefetchChatPage).toHaveBeenCalledWith("chat-1");
  } finally {
    jest.useRealTimers();
  }
});

test("a pointer that crosses a row requests no chat", async () => {
  jest.useFakeTimers();
  try {
    render(<ChatButton chatSession={chatSession} />);
    const user = setupUser({ advanceTimers: jest.advanceTimersByTime });
    const link = screen.getByRole("link", { name: "Quarterly plan" });
    await user.hover(link);
    await user.unhover(link);
    act(() => {
      jest.advanceTimersByTime(1000);
    });
    expect(mockPrefetchChatPage).not.toHaveBeenCalled();
  } finally {
    jest.useRealTimers();
  }
});

test("a press on a row requests its chat at once", async () => {
  render(<ChatButton chatSession={chatSession} />);
  await setupUser().pointer({
    keys: "[MouseLeft>]",
    target: screen.getByRole("link", { name: "Quarterly plan" }),
  });
  expect(mockPrefetchChatPage).toHaveBeenCalledWith("chat-1");
});

test("Regenerate Title in a project also refreshes the projects", async () => {
  mockFetchProjects.mockResolvedValue(undefined);
  render(
    <ChatButton
      chatSession={chatSession}
      project={{
        id: 7,
        name: "Plans",
        description: null,
        created_at: chatSession.time_created,
        user_id: "user-1",
        instructions: null,
        chat_sessions: [chatSession],
      }}
    />
  );
  fireEvent.contextMenu(screen.getByTestId("ChatButton"));
  fireEvent.click(
    await screen.findByRole("menuitem", { name: "Regenerate Title" })
  );
  await waitFor(() => expect(mockFetchProjects).toHaveBeenCalled());
});

test("a demo chat has no rename or menu actions", () => {
  render(<ChatButton chatSession={{ ...chatSession, id: "dev-chat-1" }} />);
  fireEvent.doubleClick(screen.getByTestId("ChatButton"));
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  expect(screen.queryByTestId("ChatButton/options")).not.toBeInTheDocument();
});

test("a demo chat shows its shortcut", () => {
  render(
    <ChatButton
      chatSession={{ ...chatSession, id: "dev-chat-1" }}
      jumpShortcut={{ label: "⌘1", width: "2rem" }}
    />
  );
  expect(screen.getByText("⌘1")).toBeInTheDocument();
});

import {
  act,
  render,
  screen,
  setupUser,
  waitFor,
} from "@tests/setup/test-utils";
import type { PinnedHostedPage } from "@onyx-ai/shared/api";
import { ChatSessionSharedStatus, type ChatSession } from "@/app/app/types";
import { hostedPagePath } from "@/lib/hostedPages/svc";
import type { Project } from "@/lib/projects/types";
import type { ChatButtonProps } from "@/sections/sidebar/ChatButton";
import { usePins } from "@/lib/sidebar/hooks";
import PinnedRows from "@/sections/sidebar/PinnedRows";

function Rows() {
  return <PinnedRows pins={usePins()} />;
}

let mockEnabled = true;
let mockPathname = "/app";
let mockPinnedChatSessions: ChatSession[] = [];
let mockProjects: Project[] = [];

jest.mock("@/lib/settings/hooks", () => ({
  ...jest.requireActual<typeof import("@/lib/settings/hooks")>(
    "@/lib/settings/hooks"
  ),
  useSettings: () => ({ hosted_pages_enabled: mockEnabled }),
}));
jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  usePathname: () => mockPathname,
}));
jest.mock("@/hooks/useChatSessions", () => ({
  __esModule: true,
  default: () => ({ pinnedChatSessions: mockPinnedChatSessions }),
}));
jest.mock("@/lib/projects/hooks", () => ({
  useProjects: () => ({ projects: mockProjects }),
}));
jest.mock("@/lib/navigation/hooks", () => ({
  useAppPosition: () => ({ isChat: () => false, chat: () => null }),
}));
// The chat row has its own tests. This one shows which chat and project it got.
jest.mock("@/sections/sidebar/ChatButton", () => ({
  __esModule: true,
  default: ({ chatSession, project, nested, pinMarker }: ChatButtonProps) => (
    <a
      href={`/app?chatId=${chatSession.id}`}
      data-testid="ChatButton"
      data-project={project?.name}
      data-nested={String(nested)}
      data-pin-marker={String(pinMarker)}
    >
      {chatSession.name}
    </a>
  ),
}));

const BOARD: PinnedHostedPage = {
  artifact_id: "5b1d2c3e-0000-4000-8000-000000000001",
  name: "board.html",
  title: "Team board",
  pinned_at: "2026-12-30T10:00:00Z",
};
const NOTES: PinnedHostedPage = {
  artifact_id: "5b1d2c3e-0000-4000-8000-000000000002",
  name: "notes.html",
  title: null,
  pinned_at: "2026-12-30T12:00:00Z",
};

function chat(id: string, name: string, pinnedAt: string): ChatSession {
  return {
    id,
    name,
    persona_id: 0,
    time_created: "2026-12-01T00:00:00+00:00",
    time_updated: "2026-12-01T00:00:00+00:00",
    shared_status: ChatSessionSharedStatus.Private,
    project_id: null,
    current_alternate_model: "",
    current_temperature_override: null,
    current_reasoning_effort_override: null,
    pinned_at: pinnedAt,
  };
}

function json(body: unknown): Response {
  return new Response(JSON.stringify(body), { status: 200 });
}

describe("PinnedRows", () => {
  let fetchMock: jest.SpiedFunction<typeof fetch>;

  beforeEach(() => {
    fetchMock = jest.spyOn(global, "fetch");
  });

  afterEach(() => {
    jest.restoreAllMocks();
    mockEnabled = true;
    mockPathname = "/app";
    mockPinnedChatSessions = [];
    mockProjects = [];
  });

  async function renderSection(pages: PinnedHostedPage[]) {
    fetchMock.mockResolvedValueOnce(json(pages));
    const view = render(<Rows />);
    await act(async () => {});
    return view;
  }

  test("lists each pinned artifact, newest pin first, as a link with the file's label", async () => {
    await renderSection([BOARD, NOTES]);
    expect(fetchMock).toHaveBeenCalledWith("/api/chat/pinned-pages");
    const links = screen.getAllByRole("link");
    expect(links).toHaveLength(2);
    expect(screen.getAllByRole("img", { name: "Pinned" })).toHaveLength(2);
    expect(links[0]).toHaveAccessibleName("notes.html");
    expect(links[1]).toHaveAccessibleName("Team board");
    expect(links[0]).toHaveAttribute("href", hostedPagePath(NOTES.artifact_id));
    expect(links[1]).toHaveAttribute("href", hostedPagePath(BOARD.artifact_id));
  });

  test("shows a pinned chat as a chat row, in pin order among the artifacts", async () => {
    mockPinnedChatSessions = [
      chat("chat-1", "Quarterly plan", "2026-12-30T11:00:00+00:00"),
    ];
    await renderSection([BOARD, NOTES]);
    const links = screen.getAllByRole("link");
    expect(links).toHaveLength(3);
    expect(links[0]).toHaveAccessibleName("notes.html");
    expect(links[1]).toHaveAccessibleName("Quarterly plan");
    expect(links[2]).toHaveAccessibleName("Team board");
    expect(links[1]).toHaveAttribute("data-testid", "ChatButton");
    expect(links[1]).toHaveAttribute("data-pin-marker", "true");
  });

  test("shows a pinned chat while hosted pages are off", async () => {
    mockEnabled = false;
    mockPinnedChatSessions = [
      chat("chat-1", "Quarterly plan", "2026-12-30T11:00:00+00:00"),
    ];
    render(<Rows />);
    await act(async () => {});
    expect(fetchMock).not.toHaveBeenCalled();
    expect(screen.getByRole("link")).toHaveAccessibleName("Quarterly plan");
  });

  test("gives the row of a project's chat its project, without the indent", async () => {
    const pinned = chat("chat-2", "Launch notes", "2026-12-30T11:00:00+00:00");
    mockPinnedChatSessions = [pinned];
    mockProjects = [
      {
        id: 7,
        name: "Launch",
        description: null,
        created_at: "2026-12-01T00:00:00Z",
        user_id: "user-1",
        instructions: null,
        chat_sessions: [pinned],
      },
    ];
    await renderSection([]);
    const row = screen.getByTestId("ChatButton");
    expect(row).toHaveAttribute("data-project", "Launch");
    expect(row).toHaveAttribute("data-nested", "false");
  });

  test("highlights the row of the open page", async () => {
    mockPathname = hostedPagePath(NOTES.artifact_id);
    await renderSection([BOARD, NOTES]);
    const [notes, board] = screen.getAllByRole("link");
    expect(notes).toHaveAttribute("aria-current", "true");
    expect(board).not.toHaveAttribute("aria-current", "true");
  });

  test("unpins a page from its row", async () => {
    const user = setupUser();
    await renderSection([BOARD]);
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }));
    fetchMock.mockResolvedValueOnce(json([]));
    await user.click(screen.getByRole("button", { name: "Unpin" }));
    expect(fetchMock).toHaveBeenCalledWith(
      `/api/chat/pages/${BOARD.artifact_id}/pin`,
      expect.objectContaining({ method: "DELETE" })
    );
    await waitFor(() =>
      expect(screen.queryByRole("link")).not.toBeInTheDocument()
    );
  });

  test("shows nothing with no pins", async () => {
    const { container } = await renderSection([]);
    expect(container).toBeEmptyDOMElement();
  });

  test("shows nothing while the first read loads", () => {
    fetchMock.mockReturnValueOnce(new Promise(() => {}));
    const { container } = render(<Rows />);
    expect(container).toBeEmptyDOMElement();
  });

  test("asks for nothing and shows nothing while hosted pages are off", async () => {
    mockEnabled = false;
    const { container } = render(<Rows />);
    await act(async () => {});
    expect(fetchMock).not.toHaveBeenCalled();
    expect(container).toBeEmptyDOMElement();
  });
});

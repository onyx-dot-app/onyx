import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import type { HostedPageSearchResponse } from "@onyx-ai/shared/api";
import { Button } from "@opal/components";
import { DEFAULT_SETTINGS } from "@/lib/settings/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import ChatSearchCommandMenu, {
  ChatSearchTrigger,
} from "@/sections/sidebar/ChatSearchCommandMenu";

const ARTIFACT_ID = "5b1d2c3e-0000-4000-8000-000000000000";
const RECENT = "/api/chat/page-search?page=1&page_size=20";
const FOUND: HostedPageSearchResponse = {
  pages: [
    {
      artifact_id: ARTIFACT_ID,
      title: "Sales board",
      name: "board.html",
      published_at: "2026-12-01T00:00:00Z",
    },
  ],
  has_more: false,
};

const mockGo = jest.fn();
const mockNavigation = { go: mockGo };
jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  useNavigation: () => mockNavigation,
}));
jest.mock("@opal/layouts", () => ({
  ...jest.requireActual<typeof import("@opal/layouts")>("@opal/layouts"),
  useSidebarState: () => ({ setFolded: jest.fn() }),
}));
jest.mock("@/lib/sidebar/hooks", () => ({
  __esModule: true,
  default: () => ({
    results: [],
    isSearching: false,
    hasMore: false,
    isLoadingMore: false,
    sentinelRef: { current: null },
  }),
  useChatPanelShown: () => false,
}));
jest.mock("@/providers/QueryControllerProvider", () => ({
  useQueryController: () => ({ state: { phase: "idle", appMode: "chat" } }),
}));
jest.mock("@/lib/navigation/hooks", () => ({
  useAppPosition: () => ({ isNewSession: () => false, openChat: jest.fn() }),
}));
jest.mock("@/lib/shortcuts/hooks", () => ({
  useChatShortcutActions: () => ({
    newChat: jest.fn(),
    toggleModelPicker: jest.fn(),
    previousChat: jest.fn(),
    nextChat: jest.fn(),
  }),
}));

Element.prototype.scrollIntoView = jest.fn();

async function openMenu(hostedPagesEnabled: boolean) {
  const user = setupUser();
  render(
    <ChatSearchCommandMenu>
      <ChatSearchTrigger>
        {(open) => <Button onClick={open}>Search Chats</Button>}
      </ChatSearchTrigger>
    </ChatSearchCommandMenu>,
    {
      swrConfig: {
        fallback: {
          [SWR_KEYS.settings]: {
            ...DEFAULT_SETTINGS,
            ee_features_enabled: false,
            hosted_pages_enabled: hostedPagesEnabled,
          },
        },
      },
    }
  );
  await user.click(screen.getByRole("button", { name: "Search Chats" }));
  return user;
}

describe("the artifacts of ChatSearchCommandMenu", () => {
  beforeEach(() => mockGo.mockClear());
  afterEach(() => jest.restoreAllMocks());

  test("shows the user's recent artifacts as a group", async () => {
    const fetchMock = mockFetch({ [RECENT]: FOUND });
    await openMenu(true);

    expect(await screen.findByText("Sales board")).toBeVisible();
    expect(screen.getByText("Recent Artifacts")).toBeVisible();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  test("a typed query searches the artifacts", async () => {
    const fetchMock = mockFetch({
      [RECENT]: { pages: [], has_more: false },
      [`${RECENT}&query=board`]: FOUND,
    });
    const user = await openMenu(true);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    expect(screen.queryByText("Recent Artifacts")).not.toBeInTheDocument();

    await user.type(screen.getByRole("textbox"), "board");

    expect(await screen.findByText("Artifacts")).toBeVisible();
    expect(screen.getByText("board")).toBeVisible();
    expect(fetchMock).toHaveBeenLastCalledWith(`${RECENT}&query=board`);
  });

  test("shows no group and reads nothing while artifacts are off", async () => {
    const fetchMock = mockFetch({});
    await openMenu(false);

    expect(await screen.findByText("Shortcuts")).toBeVisible();
    expect(screen.queryByText("Recent Artifacts")).not.toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  test("a selected artifact opens at its link and closes the menu", async () => {
    mockFetch({ [RECENT]: FOUND });
    const user = await openMenu(true);

    await user.click(await screen.findByText("Sales board"));

    expect(mockGo).toHaveBeenCalledWith(`/artifacts/${ARTIFACT_ID}`);
    await waitFor(() =>
      expect(screen.queryByText("Sales board")).not.toBeInTheDocument()
    );
  });
});

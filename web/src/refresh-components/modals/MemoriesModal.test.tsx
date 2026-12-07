import { fireEvent, render, screen } from "@tests/setup/test-utils";
import MemoriesModal from "@/refresh-components/modals/MemoriesModal";

const mockUseUser = jest.fn();
const mockGo = jest.fn();

jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  useNavigation: () => ({ go: mockGo }),
}));

jest.mock("@/providers/UserProvider", () => ({
  useUser: () => mockUseUser(),
}));

jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => ({ appName: "Onyx" }),
}));

function renderModal(enableMemoryTool: boolean) {
  mockUseUser.mockReturnValue({
    user: {
      personalization: { memories: [], enable_memory_tool: enableMemoryTool },
    },
    refreshUser: jest.fn(),
  });
  render(<MemoriesModal />);
}

const EDIT_INPUT = "Tell Onyx what to change";

test("With no files, the window explains memory and offers the edit input", () => {
  renderModal(true);
  expect(screen.getByPlaceholderText(EDIT_INPUT)).toBeInTheDocument();
});

test("The edit input is hidden while the memory tool is off", () => {
  renderModal(false);
  expect(screen.queryByPlaceholderText(EDIT_INPUT)).not.toBeInTheDocument();
});

test("Sending a request opens a chat that sends it about the open file", async () => {
  mockUseUser.mockReturnValue({
    user: {
      personalization: {
        memories: [
          {
            path: "travel.md",
            content: "- Likes trains",
            updated_at: "2026-12-01T00:00:00Z",
            sources: [],
          },
        ],
        enable_memory_tool: true,
      },
    },
    refreshUser: jest.fn(),
  });
  render(<MemoriesModal initialPath="travel.md" />);
  const input = screen.getByPlaceholderText(EDIT_INPUT);
  fireEvent.change(input, { target: { value: "I prefer planes now" } });
  fireEvent.keyDown(input, { key: "Enter" });
  const url = new URL(mockGo.mock.calls[0][0], "http://x");
  expect(url.pathname).toBe("/app");
  expect(url.searchParams.get("user-prompt")).toBe(
    "In my memory file travel.md, change: I prefer planes now"
  );
  expect(url.searchParams.get("send-on-load")).toBe("true");
});

test("A file opened by name that is gone shows as missing", () => {
  mockUseUser.mockReturnValue({
    user: {
      personalization: {
        memories: [
          {
            path: "MEMORY.md",
            content: "- a",
            updated_at: "2026-12-01",
            sources: [],
          },
        ],
        enable_memory_tool: true,
      },
    },
    refreshUser: jest.fn(),
  });
  render(<MemoriesModal initialPath="topics/home.md" />);
  expect(
    screen.getByText("topics/home.md no longer exists")
  ).toBeInTheDocument();
});

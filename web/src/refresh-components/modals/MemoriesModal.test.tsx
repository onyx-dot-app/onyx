import { render, screen } from "@tests/setup/test-utils";
import MemoriesModal from "@/refresh-components/modals/MemoriesModal";

const mockUseUser = jest.fn();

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

test("With no files, the window explains memory and offers Edit Memory", () => {
  renderModal(true);
  expect(screen.getByText("Edit Memory")).toBeInTheDocument();
});

test("Edit Memory is hidden while the memory tool is off", () => {
  renderModal(false);
  expect(screen.queryByText("Edit Memory")).not.toBeInTheDocument();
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

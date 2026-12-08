import { act, render, screen, setupUser } from "@tests/setup/test-utils";
import type { ReactElement } from "react";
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

const mockSettings = jest.fn(() => ({
  appName: "Onyx",
  memory_enabled: true as boolean | undefined,
}));

jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => mockSettings(),
}));

/** Renders the window and lets its refresh of the files settle. */
async function renderSettled(ui: ReactElement) {
  await act(async () => {
    render(ui);
  });
}

async function renderModal(enableMemoryTool: boolean) {
  mockUseUser.mockReturnValue({
    user: {
      personalization: { memories: [], enable_memory_tool: enableMemoryTool },
    },
    refreshUser: jest.fn().mockResolvedValue(true),
  });
  await renderSettled(<MemoriesModal />);
}

const EDIT_INPUT = { name: "Message input" };

test("With no files, the window explains memory and offers the edit input", async () => {
  await renderModal(true);
  expect(screen.getByRole("textbox", EDIT_INPUT)).toBeInTheDocument();
});

test("The edit input is hidden while the memory tool is off", async () => {
  await renderModal(false);
  expect(screen.queryByRole("textbox", EDIT_INPUT)).not.toBeInTheDocument();
});

test("Sending a request opens a chat that sends it as a memory update", async () => {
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
    refreshUser: jest.fn().mockResolvedValue(true),
  });
  await renderSettled(<MemoriesModal initialPath="travel.md" />);
  const user = setupUser();
  await user.type(
    screen.getByRole("textbox", EDIT_INPUT),
    "I prefer planes now{Enter}"
  );
  const url = new URL(mockGo.mock.calls[0][0], "http://x");
  expect(url.pathname).toBe("/app");
  expect(url.searchParams.get("user-prompt")).toBe(
    "Update my memory: I prefer planes now"
  );
  expect(url.searchParams.get("send-on-load")).toBe("true");
});

test("A file opened by name that is gone shows as missing once the files load", async () => {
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
    refreshUser: jest.fn().mockResolvedValue(true),
  });
  render(<MemoriesModal initialPath="topics/home.md" />);
  // The cached files can predate it, so the window waits for the refresh.
  expect(
    screen.queryByText("topics/home.md no longer exists")
  ).not.toBeInTheDocument();
  expect(
    await screen.findByText("topics/home.md no longer exists")
  ).toBeInTheDocument();
});

test("A file asked for while the refresh fails is not called missing", async () => {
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
    refreshUser: jest.fn().mockResolvedValue(false),
  });
  render(<MemoriesModal initialPath="topics/home.md" />);
  expect(
    await screen.findByText("Could not load your memory")
  ).toBeInTheDocument();
  expect(
    screen.queryByText("topics/home.md no longer exists")
  ).not.toBeInTheDocument();
});

test("The edit input is hidden while an admin has memory off", async () => {
  mockSettings.mockReturnValue({ appName: "Onyx", memory_enabled: false });
  await renderModal(true);
  expect(screen.queryByRole("textbox", EDIT_INPUT)).not.toBeInTheDocument();
  mockSettings.mockReturnValue({ appName: "Onyx", memory_enabled: true });
});

test("A link to a deleted file shows it as missing, not another file", async () => {
  mockUseUser.mockReturnValue({
    user: {
      personalization: {
        memories: [
          {
            path: "MEMORY.md",
            content: "- See [[pets]]",
            updated_at: "2026-12-01",
            sources: [],
          },
        ],
        enable_memory_tool: true,
      },
    },
    refreshUser: jest.fn().mockResolvedValue(true),
  });
  await renderSettled(<MemoriesModal />);
  const user = setupUser();
  await user.click(screen.getByRole("link", { name: "pets" }));
  expect(screen.getByText("pets.md no longer exists")).toBeInTheDocument();
});

test("Opened from a chat, the window has no edit input", async () => {
  mockUseUser.mockReturnValue({
    user: { personalization: { memories: [], enable_memory_tool: true } },
    refreshUser: jest.fn().mockResolvedValue(true),
  });
  await renderSettled(<MemoriesModal showEditInput={false} />);
  expect(screen.queryByRole("textbox", EDIT_INPUT)).not.toBeInTheDocument();
});

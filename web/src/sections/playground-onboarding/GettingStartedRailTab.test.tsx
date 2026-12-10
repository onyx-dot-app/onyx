/**
 * @jest-environment jsdom
 */
import type { LinkProps } from "@opal/navigation";
import { render, screen } from "@tests/setup/test-utils";
import type { GettingStarted } from "@/lib/playground-onboarding/hooks";
import GettingStartedRailTab from "@/sections/playground-onboarding/GettingStartedRailTab";

let mockProgress: GettingStarted | null = null;
let mockWindow = "agents";
let mockFolded = false;

jest.mock("@/lib/playground-onboarding/hooks", () => ({
  useGettingStarted: () => mockProgress,
}));
jest.mock("@/lib/sidebar/hooks", () => ({
  useSidebarWindow: () => mockWindow,
}));
jest.mock("@opal/layouts", () => ({
  ...jest.requireActual<typeof import("@opal/layouts")>("@opal/layouts"),
  useSidebarState: () => ({ folded: mockFolded, setFolded: jest.fn() }),
}));

function progress(done: number, total = 5): GettingStarted {
  return {
    useCase: "hr",
    steps: [],
    done,
    total,
    current: done === total ? null : "question",
    stillIndexing: false,
    hide: jest.fn(),
  };
}

const CHAT_LINK: LinkProps = { href: "/app", onClick: jest.fn() };

function renderTab() {
  render(<GettingStartedRailTab chatLink={CHAT_LINK} />);
}

beforeEach(() => {
  mockProgress = progress(2);
  mockWindow = "agents";
  mockFolded = false;
});

describe("getting started rail tab", () => {
  test("stands in for the card in another window and opens Chats", () => {
    renderTab();

    const link = screen.getByRole("link", { name: "Get started: 2 of 5" });
    expect(link).toHaveAttribute("href", "/app");
  });

  test("is not there while the Chats panel shows the card", () => {
    mockWindow = "chat";
    renderTab();

    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });

  test("is there in Chats with the panel folded", () => {
    mockWindow = "chat";
    mockFolded = true;
    renderTab();

    expect(
      screen.getByRole("link", { name: "Get started: 2 of 5" })
    ).toBeVisible();
  });

  test("is not there without a checklist", () => {
    mockProgress = null;
    renderTab();

    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });
});

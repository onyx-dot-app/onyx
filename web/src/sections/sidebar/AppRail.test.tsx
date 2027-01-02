import { render, screen } from "@tests/setup/test-utils";
import { SidebarStateProvider } from "@opal/layouts";
import AppRail from "@/sections/sidebar/AppRail";

let mockAnonymous = false;
let mockWindow = "chat";

jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({
    hasAdminAccess: false,
    user: { id: "user-1", is_anonymous_user: mockAnonymous },
  }),
}));
jest.mock("@/lib/app/components", () => ({
  AccountPopover: () => null,
  SidebarLogoMark: () => null,
}));
jest.mock("@/sections/playground-onboarding/GettingStartedRailTab", () => ({
  __esModule: true,
  default: () => null,
}));
jest.mock("@/lib/scheduledTasks/hooks", () => ({
  useUnviewedChatScheduledTaskCount: () => 0,
}));
jest.mock("@/lib/sidebar/hooks", () => ({
  useRailLink: () => () => ({ href: "/app", onClick: jest.fn() }),
  useRecordWindowPlace: () => undefined,
  useSidebarWindow: () => mockWindow,
}));

afterEach(() => {
  mockAnonymous = false;
  mockWindow = "chat";
});

test.each([false, true])(
  "Customize shows for a signed-in user and a guest (anonymous %s)",
  (anonymous) => {
    mockAnonymous = anonymous;
    render(
      <SidebarStateProvider>
        <AppRail />
      </SidebarStateProvider>
    );
    expect(screen.getByTestId("AppRail/chat")).toBeInTheDocument();
    // A guest's Customize shows only the agent catalog.
    expect(screen.getByTestId("AppRail/customize")).toBeInTheDocument();
    expect(screen.queryByTestId("AppRail/agents")).not.toBeInTheDocument();
  }
);

test("a change of window keeps each tab mounted", () => {
  // A new element each time: React skips a render of the same element.
  const rail = () => (
    <SidebarStateProvider>
      <AppRail />
    </SidebarStateProvider>
  );
  const { rerender } = render(rail());
  const tabOf = (name: string) =>
    screen.getByTestId(`AppRail/${name}`).querySelector("a");
  const chat = tabOf("chat");
  const customize = tabOf("customize");
  expect(chat).not.toBeNull();
  expect(customize).not.toBeNull();
  expect(screen.getByTestId("AppRail/chat")).toHaveAttribute("data-rail-peek");

  mockWindow = "customize";
  rerender(rail());

  // The window did change: the peek moved to the Customize tab.
  expect(screen.getByTestId("AppRail/customize")).toHaveAttribute(
    "data-rail-peek"
  );
  expect(screen.getByTestId("AppRail/chat")).not.toHaveAttribute(
    "data-rail-peek"
  );
  expect(tabOf("chat")).toBe(chat);
  expect(tabOf("customize")).toBe(customize);
});

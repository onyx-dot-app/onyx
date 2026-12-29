import { render, screen } from "@tests/setup/test-utils";
import { SidebarStateProvider } from "@opal/layouts";
import AppRail from "@/sections/sidebar/AppRail";

let mockAnonymous = false;
let mockWindow = "chat";
let mockLibraryEnabled = true;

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
jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => ({ library_enabled: mockLibraryEnabled }),
}));
jest.mock("@/lib/sidebar/hooks", () => ({
  useRailLink: () => () => ({ href: "/app", onClick: jest.fn() }),
  useRecordWindowPlace: () => undefined,
  useSidebarWindow: () => mockWindow,
}));

afterEach(() => {
  mockAnonymous = false;
  mockWindow = "chat";
  mockLibraryEnabled = true;
});

test.each([
  [true, true],
  [false, false],
])(
  "the Library tab shows only when the deployment has the Library (%s)",
  (libraryEnabled, shown) => {
    mockLibraryEnabled = libraryEnabled;
    render(
      <SidebarStateProvider>
        <AppRail />
      </SidebarStateProvider>
    );
    expect(screen.getByTestId("AppRail/chat")).toBeInTheDocument();
    expect(screen.queryByTestId("AppRail/library") !== null).toBe(shown);
  }
);

test.each([
  [false, true],
  [true, false],
])(
  "Library and Customize show only for a signed-in user (anonymous %s)",
  (anonymous, shown) => {
    mockAnonymous = anonymous;
    render(
      <SidebarStateProvider>
        <AppRail />
      </SidebarStateProvider>
    );
    expect(screen.getByTestId("AppRail/chat")).toBeInTheDocument();
    for (const name of ["library", "customize"])
      expect(screen.queryByTestId(`AppRail/${name}`) !== null).toBe(shown);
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
  const agents = tabOf("agents");
  expect(chat).not.toBeNull();
  expect(agents).not.toBeNull();
  expect(screen.getByTestId("AppRail/chat")).toHaveAttribute("data-rail-peek");

  mockWindow = "agents";
  rerender(rail());

  // The window did change: the peek moved to the Agents tab.
  expect(screen.getByTestId("AppRail/agents")).toHaveAttribute(
    "data-rail-peek"
  );
  expect(screen.getByTestId("AppRail/chat")).not.toHaveAttribute(
    "data-rail-peek"
  );
  expect(tabOf("chat")).toBe(chat);
  expect(tabOf("agents")).toBe(agents);
});

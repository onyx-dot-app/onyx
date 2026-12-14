import { render, screen } from "@tests/setup/test-utils";
import { SidebarStateProvider } from "@opal/layouts";
import AppRail from "@/sections/sidebar/AppRail";

let mockAnonymous = false;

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
  useSidebarWindow: () => "chat",
}));

afterEach(() => {
  mockAnonymous = false;
});

test.each([
  [false, true],
  [true, false],
])(
  "Customize shows only for a signed-in user (anonymous %s)",
  (anonymous, shown) => {
    mockAnonymous = anonymous;
    render(
      <SidebarStateProvider>
        <AppRail />
      </SidebarStateProvider>
    );
    expect(screen.getByTestId("AppRail/chat")).toBeInTheDocument();
    expect(screen.queryByTestId("AppRail/customize") !== null).toBe(shown);
  }
);

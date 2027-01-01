import { render, renderHook, screen, setupUser } from "@tests/setup/test-utils";
import { useRailLink, useWindowHomes } from "@/lib/sidebar/hooks";
import {
  clearWindowPlaces,
  rememberWindowPlace,
} from "@/lib/sidebar/windowPlaces";

const mockReset = jest.fn();
type MockUser = { id: string; is_anonymous_user: boolean } | null;
let mockUser: MockUser = { id: "user-1", is_anonymous_user: false };
let mockResolution: "loading" | "resolved" = "resolved";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => "/app",
  useSearchParams: () => new URLSearchParams(),
}));
jest.mock("@/providers/QueryControllerProvider", () => ({
  useQueryController: () => ({
    reset: mockReset,
  }),
}));

jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({
    adminCapabilities: [],
    user: mockUser,
    userResolution: mockResolution,
  }),
}));

function ChatsHome() {
  const homes = useWindowHomes();
  return <a {...homes.chat}>Chats</a>;
}

test("Chats' home clears the query of the new session shown", async () => {
  render(<ChatsHome />);
  await setupUser().click(screen.getByRole("link", { name: "Chats" }));
  expect(mockReset).toHaveBeenCalledTimes(1);
  expect(mockReset).toHaveBeenCalledWith("chat");
});

test.each<[string, MockUser, string]>([
  [
    "a signed-in user",
    { id: "user-1", is_anonymous_user: false },
    "/app/customize/skills",
  ],
  [
    "a guest",
    { id: "user-1", is_anonymous_user: true },
    "/app/customize/agents",
  ],
  ["a user still loading", null, "/app/customize/agents"],
])("Customize's home for %s is %s", (_who, user, href) => {
  mockUser = user;
  mockResolution = user ? "resolved" : "loading";
  function CustomizeHome() {
    return <a {...useWindowHomes().customize}>Customize</a>;
  }
  render(<CustomizeHome />);
  expect(screen.getByRole("link", { name: "Customize" })).toHaveAttribute(
    "href",
    href
  );
});

test.each<[string, MockUser, string]>([
  [
    "a signed-in user",
    { id: "user-1", is_anonymous_user: false },
    "/app/customize/plugins",
  ],
  [
    "a guest",
    { id: "user-1", is_anonymous_user: true },
    "/app/customize/agents",
  ],
])(
  "Customize's rail link for %s with a saved Plugins page is %s",
  (_who, user, href) => {
    mockUser = user;
    mockResolution = "resolved";
    clearWindowPlaces();
    rememberWindowPlace("customize", "/app/customize/plugins");
    const { result } = renderHook(() => useRailLink());
    expect(result.current("customize").href).toBe(href);
  }
);

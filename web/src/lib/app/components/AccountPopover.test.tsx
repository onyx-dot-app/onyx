// The chip shows a skeleton while unresolved and "Anonymous" only when resolved signed-out.
import { render, screen, setupUser } from "@tests/setup/test-utils";
import AccountPopover from "@/lib/app/components/AccountPopover";
import { useUser } from "@/providers/UserProvider";
import { User } from "@/lib/types";

// Factory mock: the global stub pins userResolution to "resolved".
jest.mock("@/providers/UserProvider", () => ({ useUser: jest.fn() }));
jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  useRouter: () => ({ push: jest.fn(), replace: jest.fn() }),
  usePathname: () => "/app",
  useSearchParams: () => new URLSearchParams(),
}));
jest.mock("@/lib/app/components/NotificationsPopover", () => ({
  __esModule: true,
  default: () => null,
}));
jest.mock("@/lib/sidebar/hooks", () => ({
  __esModule: true,
  useSidebarWindow: () => "chat",
  useRailLink: () => () => ({ href: "/app/settings/account" }),
}));
jest.mock("@/hooks/useScreenSize", () => ({
  __esModule: true,
  default: () => ({ isMobile: false }),
}));
let mockHostedPages: boolean | undefined;
jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => ({
    vectorDbEnabled: false,
    hosted_pages_enabled: mockHostedPages,
  }),
}));
jest.mock("@/hooks/useNotifications", () => ({
  useNotificationSummary: () => ({ undismissedCount: 0, refresh: jest.fn() }),
}));

const mockedUseUser = jest.mocked(useUser);

function setUser(
  user: User | null,
  userResolution: "loading" | "unavailable" | "resolved"
) {
  mockedUseUser.mockReturnValue({
    user,
    userResolution,
  } as ReturnType<typeof useUser>);
}

it("shows a skeleton instead of Anonymous while the user is unresolved", () => {
  setUser(null, "loading");
  render(<AccountPopover />);
  expect(screen.getByRole("status", { name: "Loading" })).toBeInTheDocument();
  expect(screen.queryByText("Anonymous")).not.toBeInTheDocument();
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});

it("shows a neutral label, not Anonymous, when the user is unavailable", () => {
  setUser(null, "unavailable");
  render(<AccountPopover />);
  expect(screen.getByText("Account")).toBeInTheDocument();
  expect(screen.queryByText("Anonymous")).not.toBeInTheDocument();
});

it("shows Anonymous for a resolved signed-out user", () => {
  setUser(null, "resolved");
  render(<AccountPopover />);
  expect(screen.getByText("Anonymous")).toBeInTheDocument();
});

it("shows the user's name once resolved", () => {
  setUser(
    {
      id: "u1",
      email: "john@example.com",
      personalization: { name: "John" },
    } as unknown as User,
    "resolved"
  );
  render(<AccountPopover />);
  expect(screen.getByText("John")).toBeInTheDocument();
});

describe("the Shared Pages row", () => {
  const JOHN = {
    id: "u1",
    email: "john@example.com",
    personalization: { name: "John" },
  } as unknown as User;

  beforeEach(() => {
    mockHostedPages = undefined;
    // Opening the menu loads the data of the settings pages ahead.
    jest
      .spyOn(global, "fetch")
      .mockImplementation(async () => new Response("[]"));
  });

  afterEach(() => jest.restoreAllMocks());

  async function openMenu(chip = "John") {
    render(<AccountPopover />);
    await setupUser().click(screen.getByText(chip));
    // A row that every user has.
    await screen.findByRole("menuitem", { name: "Help & FAQ" });
  }

  it("links to the pages shared with the user while hosted pages are on", async () => {
    mockHostedPages = true;
    setUser(JOHN, "resolved");
    await openMenu();

    expect(
      screen.getByRole("menuitem", { name: "Shared Artifacts" })
    ).toHaveAttribute("href", "/artifacts");
  });

  it("is not there while hosted pages are off", async () => {
    mockHostedPages = false;
    setUser(JOHN, "resolved");
    await openMenu();

    expect(
      screen.queryByRole("menuitem", { name: "Shared Artifacts" })
    ).toBeNull();
  });

  it("is not there for an anonymous user, who has no shares", async () => {
    mockHostedPages = true;
    setUser({ ...JOHN, is_anonymous_user: true } as User, "resolved");
    await openMenu();

    expect(
      screen.queryByRole("menuitem", { name: "Shared Artifacts" })
    ).toBeNull();
  });

  it("is not there with no user", async () => {
    mockHostedPages = true;
    setUser(null, "resolved");
    await openMenu("Anonymous");

    expect(
      screen.queryByRole("menuitem", { name: "Shared Artifacts" })
    ).toBeNull();
  });
});

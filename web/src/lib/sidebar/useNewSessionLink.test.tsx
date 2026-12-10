import { render, screen, setupUser } from "@tests/setup/test-utils";
import { useNewSessionLink } from "@/lib/sidebar/hooks";

const mockReset = jest.fn();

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
    user: { preferences: { default_app_mode: "SEARCH" } },
  }),
}));

function Links() {
  const newSessionLink = useNewSessionLink();
  return (
    <>
      <a {...newSessionLink()}>New session</a>
      <a {...newSessionLink("Make a file")}>Make a file</a>
    </>
  );
}

beforeEach(() => {
  mockReset.mockClear();
});

test("a plain new-session link resets to the saved mode", async () => {
  render(<Links />);
  await setupUser().click(screen.getByRole("link", { name: "New session" }));
  expect(mockReset).toHaveBeenCalledWith("search");
});

test("a link with a prompt resets to Chat mode", async () => {
  render(<Links />);
  await setupUser().click(screen.getByRole("link", { name: "Make a file" }));
  expect(mockReset).toHaveBeenCalledWith("chat");
});

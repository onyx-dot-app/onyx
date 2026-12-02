import { render, screen, setupUser } from "@tests/setup/test-utils";
import { useWindowHomes } from "@/lib/sidebar/hooks";

const mockReset = jest.fn();
const mockSetAppMode = jest.fn();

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
    setAppMode: mockSetAppMode,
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
  expect(mockSetAppMode).toHaveBeenCalledWith("chat");
});

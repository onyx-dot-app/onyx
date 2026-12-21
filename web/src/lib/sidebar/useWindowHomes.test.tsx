import { render, screen, setupUser } from "@tests/setup/test-utils";
import { useRailLink, useWindowHomes } from "@/lib/sidebar/hooks";
import { rememberWindowPlace } from "@/lib/sidebar/windowPlaces";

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

interface RailTabProps {
  windowName: "library" | "agents";
}

function RailTab({ windowName }: RailTabProps) {
  const railLink = useRailLink();
  return <a {...railLink(windowName)}>{windowName}</a>;
}

test("the Library rail tab opens the Library home, not its last page", () => {
  rememberWindowPlace("library", "/app/library/files/abc");
  rememberWindowPlace("agents", "/app/agents/edit/1");
  render(
    <>
      <RailTab windowName="library" />
      <RailTab windowName="agents" />
    </>
  );
  expect(screen.getByRole("link", { name: "library" })).toHaveAttribute(
    "href",
    "/app/library"
  );
  expect(screen.getByRole("link", { name: "agents" })).toHaveAttribute(
    "href",
    "/app/agents/edit/1"
  );
});

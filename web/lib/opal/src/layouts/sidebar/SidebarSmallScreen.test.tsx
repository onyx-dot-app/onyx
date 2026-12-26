import { useState } from "react";
import { act, render, screen, userEvent } from "@tests/setup/test-utils";
import {
  SidebarLayouts,
  SidebarStateProvider,
  useSidebarState,
} from "@opal/layouts";

const screenSize = { isMobile: false, isSmallScreen: true, isMounted: true };
jest.mock("@opal/hooks/useScreenSize", () => ({
  __esModule: true,
  default: () => screenSize,
}));

beforeEach(() => {
  screenSize.isSmallScreen = true;
  jest.useFakeTimers();
});

afterEach(() => {
  jest.useRealTimers();
});

function Folded() {
  return <p>{useSidebarState().folded ? "folded" : "unfolded"}</p>;
}

function Sidebar() {
  const [peek, setPeek] = useState<string | null>(null);
  return (
    <SidebarStateProvider>
      <Folded />
      <SidebarLayouts.Root
        peek={peek}
        onPeekChange={setPeek}
        rail={
          <SidebarLayouts.Rail peekKey="chat">
            <SidebarLayouts.RailPeek peekKey="chat">
              <button type="button">Chats</button>
            </SidebarLayouts.RailPeek>
          </SidebarLayouts.Rail>
        }
      >
        <SidebarLayouts.Body>
          <p>{peek === null ? "no peek" : "peek"}</p>
        </SidebarLayouts.Body>
      </SidebarLayouts.Root>
    </SidebarStateProvider>
  );
}

test("on a small screen the rail's fold button opens a peek, then closes it", async () => {
  const user = userEvent.setup({
    advanceTimers: jest.advanceTimersByTime,
  });
  render(<Sidebar />);
  expect(screen.getByText("no peek")).toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Open Sidebar" }));
  expect(screen.getByText("peek")).toBeInTheDocument();
  expect(screen.getByText("folded")).toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Close Sidebar" }));
  act(() => {
    jest.runOnlyPendingTimers();
  });
  expect(screen.getByText("no peek")).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Open Sidebar" })
  ).toBeInTheDocument();
});

test("the fold state set at full width comes back after a small screen", () => {
  screenSize.isSmallScreen = false;
  const view = render(<Sidebar />);
  expect(screen.getByText("unfolded")).toBeInTheDocument();

  screenSize.isSmallScreen = true;
  view.rerender(<Sidebar />);
  expect(screen.getByText("folded")).toBeInTheDocument();

  screenSize.isSmallScreen = false;
  view.rerender(<Sidebar />);
  expect(screen.getByText("unfolded")).toBeInTheDocument();
});

test("a touch outside the sidebar closes a peek the fold button opened", async () => {
  const user = userEvent.setup({
    advanceTimers: jest.advanceTimersByTime,
  });
  render(
    <>
      <Sidebar />
      <p>page</p>
    </>
  );
  await user.click(screen.getByRole("button", { name: "Open Sidebar" }));
  expect(screen.getByText("peek")).toBeInTheDocument();

  await user.pointer({
    keys: "[TouchA]",
    target: screen.getByText("page"),
  });
  act(() => {
    jest.runOnlyPendingTimers();
  });
  expect(screen.getByText("no peek")).toBeInTheDocument();
});

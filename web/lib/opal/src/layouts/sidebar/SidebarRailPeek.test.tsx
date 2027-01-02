import { useState } from "react";
import { render, screen, userEvent } from "@tests/setup/test-utils";
import { SidebarLayouts, SidebarStateProvider } from "@opal/layouts";

jest.mock("@opal/hooks/useScreenSize", () => ({
  __esModule: true,
  default: () => ({ isMobile: false, isSmallScreen: false, isMounted: true }),
}));

function PeekedSidebar() {
  const [peek, setPeek] = useState<string | null>("chat");
  return (
    <SidebarStateProvider defaultFolded>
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
          <button type="button">In the peek</button>
        </SidebarLayouts.Body>
      </SidebarLayouts.Root>
    </SidebarStateProvider>
  );
}

test("Escape in a peek returns focus to the peek's tab, not the fold button", async () => {
  const user = userEvent.setup();
  render(<PeekedSidebar />);
  screen.getByRole("button", { name: "In the peek" }).focus();
  await user.keyboard("{Escape}");
  expect(screen.getByRole("button", { name: "Chats" })).toHaveFocus();
});

import { SWRConfig } from "swr";
import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import AnnouncementModal from "@/sections/announcements/AnnouncementModal";

let mockNewSession = true;
let mockAnonymous = false;
jest.mock("@/lib/navigation/hooks", () => ({
  useAppPosition: () => ({ isNewSession: () => mockNewSession }),
}));
jest.mock("@/lib/playground-trial/hooks", () => ({
  usePlaygroundReadOnly: () => false,
}));
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ user: { id: "u1", is_anonymous_user: mockAnonymous } }),
}));

const fetchMock = jest.fn();

function show(feature: string, dismissed = false) {
  fetchMock.mockImplementation(() =>
    Promise.resolve({
      ok: true,
      status: 200,
      json: () =>
        Promise.resolve({
          notifications: [{ id: 7, dismissed, additional_data: { feature } }],
        }),
    })
  );
  return render(
    <SWRConfig value={{ provider: () => new Map() }}>
      <AnnouncementModal />
    </SWRConfig>
  );
}

beforeEach(() => {
  mockNewSession = true;
  mockAnonymous = false;
  fetchMock.mockReset();
  global.fetch = fetchMock;
});

test("goes through the slides, and the last button dismisses it", async () => {
  const user = setupUser();
  show("agents_in_customize_v1");
  await screen.findByText("Agents moved to Customize", { selector: "span" });
  await user.click(screen.getByText("Next", { selector: "button *" }));
  await screen.findByText("Type @ in a chat to call an agent", {
    selector: "span",
  });
  await user.click(screen.getByRole("button", { name: "Got it" }));

  await waitFor(() =>
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument()
  );
  expect(fetchMock).toHaveBeenCalledWith("/api/notifications/7/dismiss", {
    method: "POST",
  });
});

test("the close button dismisses it one time", async () => {
  const user = setupUser();
  show("agents_in_customize_v1");
  await user.click(await screen.findByRole("button", { name: "Close" }));
  await waitFor(() =>
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument()
  );
  const dismissals = fetchMock.mock.calls.filter(([url]) =>
    String(url).endsWith("/dismiss")
  );
  expect(dismissals).toHaveLength(1);
});

test("opens with no button focused, so Enter does not dismiss it", async () => {
  const user = setupUser();
  show("agents_in_customize_v1");
  const dialog = await screen.findByRole("dialog");
  await waitFor(() => expect(dialog).toHaveFocus());
  await user.keyboard("{Enter}");
  expect(dialog).toBeInTheDocument();
  expect(fetchMock).not.toHaveBeenCalledWith(
    "/api/notifications/7/dismiss",
    expect.anything()
  );
});

test("Escape dismisses it", async () => {
  const user = setupUser();
  show("agents_in_customize_v1");
  await screen.findByRole("dialog");
  await user.keyboard("{Escape}");
  await waitFor(() =>
    expect(fetchMock).toHaveBeenCalledWith("/api/notifications/7/dismiss", {
      method: "POST",
    })
  );
});

test.each([
  ["a dismissed announcement", "agents_in_customize_v1", true],
  ["an announcement this version does not know", "from_the_future", false],
])("shows nothing for %s", async (_, feature, dismissed) => {
  show(feature, dismissed);
  await waitFor(() => expect(fetchMock).toHaveBeenCalled());
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

test("asks for nothing in a chat or for an anonymous visitor", () => {
  mockNewSession = false;
  show("agents_in_customize_v1").unmount();
  mockNewSession = true;
  mockAnonymous = true;
  show("agents_in_customize_v1");
  expect(fetchMock).not.toHaveBeenCalled();
});

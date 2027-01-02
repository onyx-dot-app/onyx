import { render, screen, waitFor } from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import CustomizeSidebarContent from "@/sections/customize/CustomizeSidebarContent";
import { customFixture } from "@/lib/skills/__fixtures__/picker";
import messages from "@/i18n/messages/en.json";

const tabs = messages.customize.tabs;

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => window.location.pathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
}));
let mockAnonymous = false;
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({
    user: {
      id: "user-me",
      email: "me@example.com",
      is_anonymous_user: mockAnonymous,
    },
    userResolution: "resolved",
    isAdmin: false,
  }),
}));

afterEach(() => {
  mockAnonymous = false;
  jest.restoreAllMocks();
});

function mockSkills() {
  return mockFetch({
    "/api/integrations/catalog": [],
    "/api/plugins/chat-skills": [],
    "/api/plugins": {
      builtins: [],
      customs: [customFixture({ id: "notes", name: "meeting-notes" })],
    },
  });
}

test("the sidebar is navigation only: one link per tab, the open one selected", async () => {
  window.history.replaceState(null, "", "/app/customize/skills/notes");
  mockSkills();
  render(<CustomizeSidebarContent />);

  const skills = screen.getByRole("link", { name: tabs.skills });
  expect(skills).toHaveAttribute("href", "/app/customize/skills");
  expect(skills).toHaveAttribute("aria-current", "true");
  expect(screen.getByRole("link", { name: tabs.integrations })).toHaveAttribute(
    "href",
    "/app/customize/integrations"
  );
  expect(screen.getByRole("link", { name: tabs.plugins })).toHaveAttribute(
    "href",
    "/app/customize/plugins"
  );
  // No item of the tab is listed, and Agents comes first.
  const links = await screen.findAllByRole("link");
  expect(links.map((link) => link.getAttribute("href"))).toEqual([
    "/app/customize/agents",
    "/app/customize/skills",
    "/app/customize/integrations",
    "/app/customize/plugins",
  ]);
  expect(
    screen.queryByRole("link", { name: "meeting-notes" })
  ).not.toBeInTheDocument();
});

test("the sidebar warms the integration catalog only after a list loads", async () => {
  window.history.replaceState(null, "", "/app");
  const requests = mockSkills();
  const view = render(<CustomizeSidebarContent />);
  expect(requests).not.toHaveBeenCalled();

  window.history.replaceState(null, "", "/app/customize/skills");
  view.rerender(<CustomizeSidebarContent />);
  expect(requests.mock.calls.map(([url]) => url)).not.toContain(
    "/api/integrations/catalog"
  );
  await waitFor(() =>
    expect(requests.mock.calls.map(([url]) => url)).toContain(
      "/api/integrations/catalog"
    )
  );
});

test("a guest's sidebar has only the Agents tab", async () => {
  mockAnonymous = true;
  window.history.replaceState(null, "", "/app/customize/agents");
  mockSkills();
  render(<CustomizeSidebarContent />);

  const links = await screen.findAllByRole("link");
  expect(links).toHaveLength(1);
  expect(links[0]).toHaveAttribute("href", "/app/customize/agents");
  expect(links[0]).toHaveAccessibleName(tabs.agents);
});

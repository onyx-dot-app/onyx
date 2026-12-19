import { render, screen, within } from "@tests/setup/test-utils";
import { agents as examples } from "@/lib/dev/catalogExamples";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import CustomizeAgentsPage from "@/sections/customize/CustomizeAgentsPage";
import { Permission } from "@/lib/types";
import messages from "@/i18n/messages/en.json";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => "/app/customize/agents",
  useSearchParams: () => new URLSearchParams(),
  useParams: () => ({}),
}));

let mockGuest = false;

jest.mock("@/providers/UserProvider", () => {
  // Stable values: the pinned agents hook copies the pins on each new list.
  const context = (guest: boolean) => ({
    user: {
      id: "user-1",
      email: "me@example.com",
      is_anonymous_user: guest,
      preferences: { pinned_assistants: [] },
    },
    userResolution: "resolved",
    isAdmin: false,
    permissions: [Permission.ADD_AGENTS],
    adminCapabilities: [],
    refreshUser: () => {},
  });
  const contexts = new Map<boolean, ReturnType<typeof context>>();
  return {
    useUser: () => {
      const value = contexts.get(mockGuest) ?? context(mockGuest);
      contexts.set(mockGuest, value);
      return value;
    },
  };
});

afterEach(() => {
  mockGuest = false;
  jest.restoreAllMocks();
});

test("an empty catalog has one button with the test label", async () => {
  mockFetch({ "/api/persona": [], "/api/persona/states": [] });
  render(<CustomizeAgentsPage />);

  expect(
    await screen.findByText(messages.customize.agents.empty.title)
  ).toBeVisible();
  expect(screen.getAllByLabelText("AgentsPage/new-agent-button")).toHaveLength(
    1
  );
  expect(
    screen.getAllByRole("link", {
      name: messages.agents.navigation.newAgent.label,
    })
  ).toHaveLength(1);
});

test("a guest sees the agents they can read, with no states or controls", async () => {
  mockGuest = true;
  const [example] = examples;
  if (!example) throw new Error("The local examples have no agent.");
  // Only /api/persona answers: a request for the states fails the test.
  mockFetch({
    "/api/persona": [
      {
        ...example,
        id: 42,
        name: "Guest Agent",
        owner: { id: "user-2", email: "other@example.com" },
        owner_group: null,
      },
    ],
  });
  render(<CustomizeAgentsPage />);

  const organization = await screen.findByRole("region", {
    name: messages.customize.catalog.placement.source.organization,
  });
  expect(within(organization).getByText("Guest Agent")).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Enable Guest Agent" })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByText(messages.customize.agents.loadFailed)
  ).not.toBeInTheDocument();
});

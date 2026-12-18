import { render, screen } from "@tests/setup/test-utils";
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

let mockPermissions: string[] = [Permission.ADD_AGENTS];
let mockAnonymous = false;

jest.mock("@/providers/UserProvider", () => {
  // Stable values: the pinned agents hook copies the pins on each new list.
  const contexts = new Map<string, unknown>();
  return {
    useUser: () => {
      const key = `${mockAnonymous}:${mockPermissions.join(",")}`;
      if (!contexts.has(key))
        contexts.set(key, {
          user: {
            id: "user-1",
            email: "me@example.com",
            is_anonymous_user: mockAnonymous,
            preferences: { pinned_assistants: [] },
          },
          userResolution: "resolved",
          isAdmin: false,
          permissions: mockPermissions,
          adminCapabilities: [],
        });
      return contexts.get(key);
    },
  };
});

afterEach(() => {
  jest.restoreAllMocks();
  mockPermissions = [Permission.ADD_AGENTS];
  mockAnonymous = false;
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

test("a user who cannot add agents sees no Add button", async () => {
  mockPermissions = [];
  mockFetch({ "/api/persona": [] });
  render(<CustomizeAgentsPage />);

  expect(
    await screen.findByText(messages.customize.agents.empty.title)
  ).toBeVisible();
  expect(
    screen.queryByLabelText("AgentsPage/new-agent-button")
  ).not.toBeInTheDocument();
  expect(
    screen.queryByText(messages.agents.navigation.newAgent.label)
  ).not.toBeInTheDocument();
});

test("a guest's agent card opens a chat, since the agent page needs sign-in", async () => {
  mockAnonymous = true;
  mockFetch({
    "/api/persona": [
      {
        id: 42,
        name: "Guest Agent",
        description: "Helps guests",
        tools: [],
        starter_messages: null,
        document_sets: [],
        is_public: true,
        is_listed: true,
        display_priority: null,
        is_featured: false,
        builtin_persona: false,
        owner: null,
        owner_group: null,
        user_permission: null,
      },
    ],
  });
  render(<CustomizeAgentsPage />);

  const link = (await screen.findByText("Guest Agent")).closest("a");
  expect(link).toHaveAttribute("href", "/app?agentId=42");
});

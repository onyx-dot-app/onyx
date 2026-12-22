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

jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({
    user: {
      id: "user-1",
      email: "me@example.com",
      is_anonymous_user: false,
      preferences: { pinned_assistants: [] },
    },
    userResolution: "resolved",
    isAdmin: false,
    permissions: mockPermissions,
    adminCapabilities: [],
  }),
}));

afterEach(() => {
  jest.restoreAllMocks();
  mockPermissions = [Permission.ADD_AGENTS];
});

test("an empty catalog has one button with the test label", async () => {
  mockFetch({ "/api/persona": [] });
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

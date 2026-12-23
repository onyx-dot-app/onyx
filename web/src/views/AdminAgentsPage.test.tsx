import { render, screen } from "@tests/setup/test-utils";
import AdminAgentsPage from "@/views/AdminAgentsPage";
import { Permission } from "@/lib/types";
import messages from "@/i18n/messages/en.json";

let mockPathname = "/admin/agents";
let mockParams: { id?: string } = {};
let mockPermissions: string[] = [Permission.ADD_AGENTS];

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => mockPathname,
  useParams: () => mockParams,
}));

jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ permissions: mockPermissions }),
}));

jest.mock("@/lib/agents/hooks", () => ({
  ...jest.requireActual("@/lib/agents/hooks"),
  useAdminAgents: () => ({
    agents: [],
    error: undefined,
    isLoading: false,
    refresh: jest.fn(),
  }),
}));

jest.mock("@/sections/agents/CreateAgentPage", () => ({
  __esModule: true,
  default: () => <p>new agent editor</p>,
}));

jest.mock("@/sections/agents/AgentEditRedirect", () => ({
  __esModule: true,
  default: ({ agentId, panel }: { agentId: number; panel: string }) => (
    <p>{`redirect of agent ${agentId} in ${panel}`}</p>
  ),
}));

afterEach(() => {
  mockPathname = "/admin/agents";
  mockParams = {};
  mockPermissions = [Permission.ADD_AGENTS];
});

const addLabel = messages.agents.navigation.newAgent.label;

test("Add opens the admin editor, as on the other admin lists", () => {
  render(<AdminAgentsPage />);

  const links = screen.getAllByRole("link", { name: addLabel });
  // The header's button and the empty state's button.
  expect(links).toHaveLength(2);
  for (const link of links)
    expect(link).toHaveAttribute("href", "/admin/agents/new");
  expect(document.querySelector('a[href^="/app/customize"]')).toBeNull();
});

test("a user who cannot add agents has no Add", () => {
  mockPermissions = [];
  render(<AdminAgentsPage />);

  expect(
    screen.queryByRole("link", { name: addLabel })
  ).not.toBeInTheDocument();
});

test("the new path opens the editor in the admin panel", () => {
  mockPathname = "/admin/agents/new";
  render(<AdminAgentsPage />);

  expect(screen.getByText("new agent editor")).toBeVisible();
});

test("an old edit path goes to the agent's page in the admin panel", () => {
  mockPathname = "/admin/agents/5/edit";
  mockParams = { id: "5" };
  render(<AdminAgentsPage />);

  expect(screen.getByText("redirect of agent 5 in admin")).toBeVisible();
});

import { render, screen } from "@tests/setup/test-utils";
import AdminAgentsPage from "@/views/AdminAgentsPage";
import { Permission } from "@/lib/types";
import messages from "@/i18n/messages/en.json";

let mockPathname = "/admin/agents";
let mockParams: { id?: string } = {};
let mockPermissions: string[] = [Permission.ADD_AGENTS];
let mockAdminCapabilities: string[] = [];

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => mockPathname,
  useParams: () => mockParams,
}));

jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({
    permissions: mockPermissions,
    adminCapabilities: mockAdminCapabilities,
  }),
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

afterEach(() => {
  mockPathname = "/admin/agents";
  mockParams = {};
  mockPermissions = [Permission.ADD_AGENTS];
  mockAdminCapabilities = [];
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

test("a group manager with the scoped grant gets Add", () => {
  // The global grant is missing; the group-manager bundle carries it.
  mockPermissions = [];
  mockAdminCapabilities = [Permission.ADD_AGENTS];
  render(<AdminAgentsPage />);

  expect(screen.getAllByRole("link", { name: addLabel })).toHaveLength(2);
});

test("the new path opens the editor in the admin panel", () => {
  mockPathname = "/admin/agents/new";
  render(<AdminAgentsPage />);

  expect(screen.getByText("new agent editor")).toBeVisible();
});

import { render, screen, waitFor, within } from "@tests/setup/test-utils";
import userEvent from "@testing-library/user-event";
import { mockFetch, requestBody } from "@tests/setup/integrationTestUtils";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";
import CustomizeAgentPage from "@/sections/customize/CustomizeAgentPage";
import messages from "@/i18n/messages/en.json";

const copy = messages.agents.page;

let mockPathname = "/app/customize/agents/7";
let mockSearch = "";
const mockReplace = jest.fn();
let mockEnterpriseTier = true;

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => mockPathname,
  useSearchParams: () => new URLSearchParams(mockSearch),
  useRouter: () => ({
    push: jest.fn(),
    replace: mockReplace,
    back: jest.fn(),
    forward: jest.fn(),
    refresh: jest.fn(),
    prefetch: jest.fn(),
  }),
}));

jest.mock("@/lib/tiers/hooks", () => ({
  ...jest.requireActual("@/lib/tiers/hooks"),
  useTierAtLeast: () => mockEnterpriseTier,
}));

const agent = {
  id: 7,
  name: "Support agent",
  description: "Answers support questions",
  is_public: true,
  installation_policy: "AVAILABLE",
  builtin_persona: false,
  owner: { id: "user-1", email: "owner@example.com" },
  owner_group: null,
  document_sets: [],
  tools: [],
  user_file_ids: [],
  hierarchy_nodes: [],
  attached_documents: [],
  starter_messages: [],
  system_prompt: null,
  integrations: [
    { integration_id: 1, integration_name: "Linear", action_settings: {} },
    { integration_id: 2, integration_name: "Jira", action_settings: {} },
  ],
};

afterEach(() => {
  mockPathname = "/app/customize/agents/7";
  mockSearch = "";
  mockEnterpriseTier = true;
  mockReplace.mockReset();
  jest.restoreAllMocks();
});

test("names the agent's integrations the viewer cannot use", async () => {
  mockFetch({
    "/api/persona/7": agent,
    "/api/integrations": [
      makeMemberIntegration({ id: 1, name: "Linear" }),
      makeMemberIntegration({
        id: 2,
        name: "Jira",
        access: makeAccess({ reason: "no_access" }),
      }),
    ],
  });
  render(<CustomizeAgentPage agentId={7} />);

  expect(await screen.findByText(copy.unusable.label)).toBeVisible();
  expect(
    screen.getByText(copy.unusable.value.replace("{names}", "Jira"))
  ).toBeVisible();
});

test("shows no warning when the viewer can use every integration", async () => {
  mockFetch({
    "/api/persona/7": agent,
    "/api/integrations": [
      makeMemberIntegration({ id: 1, name: "Linear" }),
      makeMemberIntegration({ id: 2, name: "Jira" }),
    ],
  });
  render(<CustomizeAgentPage agentId={7} />);

  expect(await screen.findByText("Linear, Jira")).toBeVisible();
  expect(screen.queryByText(copy.unusable.label)).not.toBeInTheDocument();
});

const linear = [makeMemberIntegration({ id: 1, name: "Linear" })];

test("has no API tab", async () => {
  mockFetch({ "/api/persona/7": agent, "/api/integrations": linear });
  render(<CustomizeAgentPage agentId={7} />);

  expect(await screen.findByRole("tab", { name: "Overview" })).toBeVisible();
  expect(
    screen.queryByRole("tab", { name: "Use with the API" })
  ).not.toBeInTheDocument();
});

test("shows the avatar read-only to a user who cannot edit the agent", async () => {
  mockFetch({ "/api/persona/7": agent, "/api/integrations": linear });
  render(<CustomizeAgentPage agentId={7} />);

  const title = await screen.findByLabelText("admin-page-title");
  // The default avatar shows the name's first letter.
  expect(within(title).getByText("S")).toBeVisible();
  expect(
    screen.queryByRole("button", { name: copy.avatar.change })
  ).not.toBeInTheDocument();
});

test("an editor picks an icon in the header and it saves at once", async () => {
  const fetchMock = mockFetch({
    "/api/persona/7": { ...agent, permissions: { edit: true } },
    "/api/integrations": linear,
    "PATCH /api/persona/7/avatar": null,
  });
  render(<CustomizeAgentPage agentId={7} />);

  await userEvent.click(
    await screen.findByRole("button", { name: copy.avatar.change })
  );
  await userEvent.click(await screen.findByRole("button", { name: "Info" }));

  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", "/api/persona/7/avatar")).toEqual({
      uploaded_image_id: null,
      icon_name: "Info",
    })
  );
  // Only the avatar route: a whole-agent save could clear hidden fields.
  expect(
    fetchMock.mock.calls.some(
      ([input, init]) =>
        String(input) === "/api/persona/7" && init?.method === "PATCH"
    )
  ).toBe(false);
});

const skillsCopy = messages.skills;

test.each([
  [
    "an organization agent",
    { is_public: true, installation_policy: "AVAILABLE" },
    skillsCopy.installationPolicy.AVAILABLE.label,
  ],
  [
    "an organization agent that is on by default",
    { is_public: true, installation_policy: "DEFAULT" },
    skillsCopy.installationPolicy.DEFAULT.label,
  ],
  [
    "a private agent shared with people",
    {
      is_public: false,
      users: [{ id: "u2", email: "b@example.com" }],
      groups: [],
    },
    skillsCopy.adminTable.shared,
  ],
  [
    "a private agent shared with no one",
    { is_public: false, users: [], groups: [] },
    skillsCopy.adminTable.private,
  ],
])(
  "names the audience of %s as a skill's page does",
  async (_, fields, label) => {
    mockFetch({
      "/api/persona/7": { ...agent, users: [], groups: [], ...fields },
      "/api/integrations": linear,
    });
    render(<CustomizeAgentPage agentId={7} />);

    expect(
      await screen.findByText(skillsCopy.adminTable.columns.audience)
    ).toBeVisible();
    expect(screen.getByText(label)).toBeVisible();
  }
);

const STATS_PATH = "/api/analytics/assistant/7/stats";

/** The agent's routes, and the stats of any date range. */
function mockAgentAndStats(over: Record<string, unknown> = {}) {
  const routes = mockFetch({
    "/api/persona/7": { ...agent, ...over },
    "/api/integrations": linear,
  });
  const routed = routes.getMockImplementation();
  routes.mockImplementation(async (input, init) => {
    if (String(input).startsWith(`${STATS_PATH}?`))
      return new Response(
        JSON.stringify({
          // No days, so the chart shows its empty state: jsdom cannot
          // measure a drawn chart.
          daily_stats: [],
          total_messages: 1234,
          total_unique_users: 5,
        })
      );
    return routed!(input, init);
  });
  return routes;
}

const statsCopy = messages.admin.agentStats;

test("shows the agent's stats on its Activity tab", async () => {
  mockSearch = "tab=activity";
  const fetchMock = mockAgentAndStats({ permissions: { view_stats: true } });
  render(<CustomizeAgentPage agentId={7} />);

  expect(
    await screen.findByRole("tab", { name: copy.tabs.activity, selected: true })
  ).toBeVisible();
  expect(await screen.findByText("1,234")).toBeVisible();
  expect(screen.getByText(statsCopy.totalMessages.label)).toBeVisible();
  expect(
    fetchMock.mock.calls.some(([input]) =>
      String(input).startsWith(`${STATS_PATH}?start=`)
    )
  ).toBe(true);
});

test("a tab change puts the tab in the URL of the agent's page", async () => {
  mockAgentAndStats({ permissions: { view_stats: true } });
  render(<CustomizeAgentPage agentId={7} />);

  await userEvent.click(
    await screen.findByRole("tab", { name: copy.tabs.activity })
  );
  expect(mockReplace).toHaveBeenCalledWith(
    "/app/customize/agents/7?tab=activity",
    expect.anything()
  );
});

test("the admin panel's Activity tab stays in the admin panel", async () => {
  mockPathname = "/admin/agents/7";
  mockAgentAndStats({ permissions: { view_stats: true } });
  render(<CustomizeAgentPage agentId={7} from="admin" />);

  await userEvent.click(
    await screen.findByRole("tab", { name: copy.tabs.activity })
  );
  expect(mockReplace).toHaveBeenCalledWith(
    "/admin/agents/7?tab=activity",
    expect.anything()
  );
});

test.each([
  ["without permission to view the stats", { edit: true }, true],
  ["below the enterprise tier", { view_stats: true }, false],
])(
  "has no Activity tab %s",
  async (_case, permissions: Record<string, boolean>, enterpriseTier) => {
    mockEnterpriseTier = enterpriseTier;
    mockSearch = "tab=activity";
    const fetchMock = mockAgentAndStats({ permissions });
    render(<CustomizeAgentPage agentId={7} />);

    expect(
      await screen.findByRole("tab", { name: "Overview", selected: true })
    ).toBeVisible();
    expect(
      screen.queryByRole("tab", { name: copy.tabs.activity })
    ).not.toBeInTheDocument();
    expect(
      fetchMock.mock.calls.some(([input]) =>
        String(input).startsWith(STATS_PATH)
      )
    ).toBe(false);
  }
);

test("the admin menu has no stats item", async () => {
  mockPathname = "/admin/agents/7";
  mockAgentAndStats({
    is_listed: true,
    permissions: { view_stats: true, list: true },
  });
  render(<CustomizeAgentPage agentId={7} from="admin" />);

  await userEvent.click(
    await screen.findByRole("button", {
      name: `More actions for ${agent.name}`,
    })
  );
  expect(
    await screen.findByRole("menuitem", {
      name: messages.admin.agents.rowActions.unlistItem.title,
    })
  ).toBeVisible();
  expect(
    screen.queryByRole("menuitem", { name: /stats/i })
  ).not.toBeInTheDocument();
});

test("the admin page's gear opens the admin editor", async () => {
  mockPathname = "/admin/agents/7";
  mockAgentAndStats({ permissions: { edit: true } });
  render(<CustomizeAgentPage agentId={7} from="admin" />);

  expect(
    await screen.findByRole("link", { name: messages.agents.card.edit.tooltip })
  ).toHaveAttribute("href", "/admin/agents/7/edit");
});

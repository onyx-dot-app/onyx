import { PointerEventsCheckLevel } from "@testing-library/user-event";
import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { mockFetch, requestBody } from "@tests/setup/integrationTestUtils";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";
import CustomizeIntegrationsPage from "@/sections/customize/CustomizeIntegrationsPage";
import type { McpApp } from "@/lib/integrations/types";
import messages from "@/i18n/messages/en.json";

const catalogCopy = messages.customize.catalog;
const sections = catalogCopy.sections;
const connectionCopy = messages.plugins.member.connection;
const AUTHORIZATION_URL = "https://mcp.notion.com/authorize?state=attempt-1";
const mockLoadPage = jest.fn();

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => window.location.pathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
  useParams: () => ({}),
}));
jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  loadPage: (url: string) => mockLoadPage(url),
}));
let mockGlobalHolder = false;
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({
    isGlobalHolder: mockGlobalHolder,
    isScopedManager: false,
  }),
}));

const connected = { state: "connected", reason: null } as const;

const integrations = [
  makeMemberIntegration({
    id: 1,
    name: "Asana",
    status: connected,
    access: makeAccess({ state: "connected", reason: null }),
  }),
  makeMemberIntegration({
    id: 2,
    name: "Box",
    auth_mode: "shared",
    status: connected,
    access: makeAccess({ user_choice: null, user_enabled: false }),
  }),
  makeMemberIntegration({ id: 3, name: "Canva" }),
];

const NOTION_APP: McpApp = {
  key: "notion",
  name: "Notion",
  description: "Pages and databases",
  needs_oauth_client: false,
  onyx_client_available: false,
  redirect_uri: "https://onyx.example.com/oauth/callback",
  console_url: null,
  setup_steps: [],
  apis_to_enable: [],
  enable_command: null,
  access: { state: "not_connected", reason: "never_connected" },
  can_set_up: false,
  integration_id: null,
  products: [
    {
      key: "notion",
      name: "Notion",
      url: "https://mcp.notion.com/mcp",
      default_on: true,
      allowed: true,
      reason: null,
    },
  ],
};

const SALESFORCE_APP: McpApp = {
  ...NOTION_APP,
  key: "salesforce",
  name: "Salesforce",
  description: "Accounts and deals",
  needs_oauth_client: true,
  access: { state: "not_available", reason: "not_set_up" },
};

function user() {
  return setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
}

/** A catalog card, found by the name in its title; the card has no role of
 * its own. */
async function findCard(name: string): Promise<HTMLElement> {
  const card = (await screen.findByText(name)).closest<HTMLElement>(
    ".opal-select-card"
  );
  if (!card) throw new Error(`No card for ${name}`);
  return card;
}

beforeEach(() => {
  mockGlobalHolder = false;
  window.history.replaceState(null, "", "/app/customize/integrations");
});
afterEach(() => {
  jest.restoreAllMocks();
  mockLoadPage.mockClear();
});

test("the user's own integration is Created by you; any other is From your organization; an app is From Onyx", async () => {
  mockGlobalHolder = true;
  mockFetch({
    "/api/integrations": [
      ...integrations,
      makeMemberIntegration({
        id: 7,
        name: "My Server",
        access: makeAccess({ is_owner: true }),
      }),
      makeMemberIntegration({
        id: 8,
        name: "Shared Server",
        access: makeAccess({ shared_with_everyone: false }),
      }),
    ],
    "/api/integrations/mcp-apps": [NOTION_APP],
  });
  render(<CustomizeIntegrationsPage />);

  const organization = await screen.findByRole("region", {
    name: sections.organization,
  });
  for (const name of ["Asana", "Box", "Canva", "Shared Server"])
    expect(within(organization).getByText(name)).toBeInTheDocument();
  expect(within(organization).queryByText("My Server")).not.toBeInTheDocument();
  expect(
    within(screen.getByRole("region", { name: sections.builtin })).getByText(
      "Notion"
    )
  ).toBeInTheDocument();
  expect(
    screen.getByRole("link", { name: catalogCopy.filters.mine })
  ).toHaveAttribute("href", "/app/customize/integrations?filter=mine");
});

test("an integration that is an app of the catalog stays in From Onyx, also when the user added it", async () => {
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({
        id: 12,
        name: "Notion",
        access: makeAccess({ is_owner: true }),
      }),
    ],
    "/api/integrations/mcp-apps": [{ ...NOTION_APP, integration_id: 12 }],
  });
  render(<CustomizeIntegrationsPage />);

  const builtin = await screen.findByRole("region", { name: sections.builtin });
  expect(within(builtin).getByText("Notion")).toBeInTheDocument();
  expect(
    screen.queryByRole("region", { name: sections.mine })
  ).not.toBeInTheDocument();
});

test("Disconnect on a connected card sends one request that turns the integration off and deletes the user's sign-in", async () => {
  const fetchMock = mockFetch({
    "/api/integrations": integrations,
    "/api/integrations/mcp-apps": [],
    "DELETE /api/integrations/1/connection": integrations[0],
  });
  render(<CustomizeIntegrationsPage />);

  const asana = await findCard("Asana");
  expect(within(asana).getByText("Connected")).toBeVisible();
  await user().click(
    within(asana).getByRole("button", {
      name: connectionCopy.disconnect.ariaLabel.replace("{name}", "Asana"),
    })
  );
  await waitFor(() =>
    expect(
      fetchMock.mock.calls.some(
        ([url, init]) =>
          String(url) === "/api/integrations/1/connection" &&
          init?.method === "DELETE"
      )
    ).toBe(true)
  );
  expect(fetchMock).not.toHaveBeenCalledWith(
    "/api/integrations/1/enabled",
    expect.anything()
  );
});

test("a Required card shows its badge: Connect when not connected, and no Disconnect when connected", async () => {
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({
        id: 5,
        name: "Zendesk",
        access: makeAccess({ required: true }),
      }),
      makeMemberIntegration({
        id: 6,
        name: "Jira",
        status: connected,
        access: makeAccess({
          state: "connected",
          reason: null,
          required: true,
        }),
      }),
    ],
    "/api/integrations/mcp-apps": [],
  });
  render(<CustomizeIntegrationsPage />);

  const zendesk = await findCard("Zendesk");
  const badge = within(zendesk).getByText(catalogCopy.state.required);
  const connect = within(zendesk).getByRole("button", {
    name: "Connect Zendesk",
  });
  expect(
    badge.compareDocumentPosition(connect) & Node.DOCUMENT_POSITION_FOLLOWING
  ).toBeTruthy();
  const jira = await findCard("Jira");
  expect(within(jira).getByText(catalogCopy.state.required)).toBeVisible();
  expect(within(jira).getByText("Connected")).toBeVisible();
  expect(within(jira).queryByRole("button")).not.toBeInTheDocument();
});

test("an integration that is not available shows the reason to a member and Set up to a manager", async () => {
  const waiting = makeMemberIntegration({
    id: 6,
    name: "Vault Mirror",
    auth_mode: "shared",
    auth_method: "api_key",
    access: makeAccess({
      state: "not_available",
      reason: "not_set_up",
      user_enabled: false,
    }),
  });
  mockFetch({
    "/api/integrations": [waiting],
    "/api/integrations/mcp-apps": [],
  });
  const { unmount } = render(<CustomizeIntegrationsPage />);

  const card = await findCard("Vault Mirror");
  expect(
    within(card).getByText("Ask your admin to set this up.")
  ).toBeVisible();
  expect(within(card).getByText("Not available")).toBeVisible();
  expect(within(card).queryByRole("button")).not.toBeInTheDocument();
  unmount();

  mockFetch({
    "/api/integrations": [
      { ...waiting, access: { ...waiting.access, can_manage: true } },
    ],
    "/api/integrations/mcp-apps": [],
  });
  render(<CustomizeIntegrationsPage />);
  const managed = await findCard("Vault Mirror");
  // A user who can set it up gets only Set up.
  expect(within(managed).queryByText("Not available")).not.toBeInTheDocument();
  await user().click(
    within(managed).getByRole("button", { name: "Set up Vault Mirror" })
  );
  await waitFor(() =>
    expect(window.location.pathname).toBe("/admin/integrations/6")
  );
  expect(window.location.search).toBe("?tab=configuration");
});

test("a card without a description shows its ready-made app's, else its kind and host", async () => {
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({
        id: 7,
        name: "Team Linear",
        description: null,
        preset_id: "LINEAR",
        status: connected,
        access: makeAccess({ state: "connected", reason: null }),
      }),
      makeMemberIntegration({
        id: 8,
        name: "Docs Server",
        description: null,
        server_url: "https://mcp.example.com/mcp",
        status: connected,
        access: makeAccess({ state: "connected", reason: null }),
      }),
    ],
    "/api/integrations/mcp-apps": [],
  });
  render(<CustomizeIntegrationsPage />);

  const linear = await findCard("Team Linear");
  expect(
    within(linear).getByText(
      messages.customize.integrations.presetDescriptions.LINEAR
    )
  ).toBeVisible();
  const server = await findCard("Docs Server");
  expect(within(server).getByText("MCP · mcp.example.com")).toBeVisible();
});

test("Connect on an integration that needs no sign-in turns it on in one click", async () => {
  const fetchMock = mockFetch({
    "/api/integrations": integrations,
    "/api/integrations/mcp-apps": [],
    "PUT /api/integrations/2/enabled": integrations[1],
  });
  render(<CustomizeIntegrationsPage />);

  await user().click(
    await screen.findByRole("button", { name: "Connect Box" })
  );

  await waitFor(() =>
    expect(
      requestBody(fetchMock, "PUT", "/api/integrations/2/enabled")
    ).toEqual({ enabled: true })
  );
  expect(window.location.pathname).toBe("/app/customize/integrations");
});

test("Connect on an app adds it for the user and starts its sign-in", async () => {
  jest.spyOn(window, "open").mockReturnValue(null);
  const added = makeMemberIntegration({ id: 12, name: "Notion" });
  const fetchMock = mockFetch({
    "/api/integrations": integrations,
    "/api/integrations/mcp-apps": [
      NOTION_APP,
      { ...NOTION_APP, key: "asana", name: "Asana app", integration_id: 1 },
    ],
    "POST /api/integrations/mcp-apps/notion": added,
    "POST /api/integrations/12/oauth/start": {
      authorization_url: AUTHORIZATION_URL,
    },
  });
  render(<CustomizeIntegrationsPage />);

  const card = await findCard("Notion");
  expect(within(card).getByText("Pages and databases")).toBeVisible();
  // An app that the user already has shows as its integration only.
  expect(screen.queryByText("Asana app")).not.toBeInTheDocument();
  await user().click(
    within(card).getByRole("button", { name: "Connect Notion" })
  );
  await waitFor(() =>
    expect(mockLoadPage).toHaveBeenCalledWith(AUTHORIZATION_URL)
  );
  expect(
    fetchMock.mock.calls.some(
      ([url, init]) =>
        String(url) === "/api/integrations/mcp-apps/notion" &&
        init?.method === "POST"
    )
  ).toBe(true);
});

test("an app that needs setup is Not available to a member and offers Set up to a manager", async () => {
  mockFetch({
    "/api/integrations": integrations,
    "/api/integrations/mcp-apps": [SALESFORCE_APP],
  });
  const { unmount } = render(<CustomizeIntegrationsPage />);

  const card = await findCard("Salesforce");
  expect(
    within(card).getByText("Ask your admin to set this up.")
  ).toBeVisible();
  expect(within(card).getByText("Not available")).toBeVisible();
  expect(within(card).queryByRole("button")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("link", {
      name: "Manage integrations for your organization",
    })
  ).not.toBeInTheDocument();
  unmount();

  mockGlobalHolder = true;
  mockFetch({
    "/api/integrations": integrations,
    "/api/integrations/mcp-apps": [{ ...SALESFORCE_APP, can_set_up: true }],
  });
  render(<CustomizeIntegrationsPage />);
  const managed = await findCard("Salesforce");
  expect(within(managed).queryByText("Not available")).not.toBeInTheDocument();
  expect(
    screen.getByRole("link", {
      name: "Manage integrations for your organization",
    })
  ).toHaveAttribute("href", "/admin/integrations");
  await user().click(
    within(managed).getByRole("button", { name: "Set up Salesforce" })
  );
  await waitFor(() =>
    expect(window.location.pathname).toBe("/admin/integrations/new")
  );
  expect(window.location.search).toBe("?app=salesforce");
});

test("a catalog that fails to load says so, not that nothing exists", async () => {
  mockFetch({
    "/api/integrations": integrations,
    "/api/integrations/mcp-apps": () => {
      throw new Error("boom");
    },
  });
  render(<CustomizeIntegrationsPage />);

  expect(
    await screen.findByText(messages.customize.integrations.loadFailed)
  ).toBeVisible();
});

test("a search with no match says so and can be cleared", async () => {
  mockFetch({
    "/api/integrations": integrations,
    "/api/integrations/mcp-apps": [],
  });
  const u = user();
  render(<CustomizeIntegrationsPage />);
  await findCard("Box");

  await u.type(screen.getByRole("searchbox"), "zzzz");
  expect(screen.getByText("No matching integrations")).toBeVisible();

  await u.click(screen.getByRole("button", { name: "Clear search" }));
  expect(await findCard("Box")).toBeVisible();
});

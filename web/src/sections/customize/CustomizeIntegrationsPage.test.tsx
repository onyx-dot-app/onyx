import { StrictMode } from "react";
import { PointerEventsCheckLevel } from "@testing-library/user-event";
import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { toast } from "@opal/layouts";
import {
  makeDetail,
  mockFetch,
  requestBody,
} from "@tests/setup/integrationTestUtils";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";
import CustomizeIntegrationsPage from "@/sections/customize/CustomizeIntegrationsPage";
import { useMemberActionPolicies } from "@/lib/integrations/hooks";
import type { CatalogIntegrationView } from "@/lib/integrations/types";
import messages from "@/i18n/messages/en.json";

const catalogCopy = messages.customize.catalog;
const placementCopy = catalogCopy.placement;
const sections = {
  yours: "Your integrations",
  organization: placementCopy.sections.organization,
  onyx: placementCopy.sections.onyx,
};
const connectionCopy = messages.plugins.member.connection;
const addCopy = messages.admin.integrations.add;
const AUTHORIZATION_URL = "https://mcp.notion.com/authorize?state=attempt-1";
const mockLoadPage = jest.fn();

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => window.location.pathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
  useParams: () => mockParams,
}));
let mockParams: { integrationId?: string } = {};
jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  loadPage: (url: string) => mockLoadPage(url),
}));
let mockGlobalHolder = false;
let mockCreateOnly = false;
let mockScopedCreate = false;
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: (permission: string) => ({
    isGlobalHolder:
      mockGlobalHolder ||
      (mockCreateOnly && permission === "create:integrations"),
    isScopedManager: mockScopedCreate && permission === "create:integrations",
  }),
}));

let mockUserLoading = false;
jest.mock("@/providers/UserProvider", () => ({
  ...jest.requireActual("@/providers/UserProvider"),
  useUser: () => ({ isUserLoading: mockUserLoading, adminCapabilities: [] }),
}));

const connected = {
  state: "connected",
  reason: null,
  uses_organization_connection: false,
} as const;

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

const NOTION_ENTRY: CatalogIntegrationView = {
  key: "notion",
  name: "Notion",
  description: "Pages and databases",
  category: "productivity",
  needs_oauth_client: false,
  onyx_client_available: false,
  redirect_uri: "https://onyx.example.com/oauth/callback",
  console_url: null,
  apis_to_enable: [],
  setup_steps: [],
  enable_command: null,
  can_set_up: true,
  can_set_up_personally: true,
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

const SALESFORCE_ENTRY: CatalogIntegrationView = {
  ...NOTION_ENTRY,
  key: "salesforce",
  name: "Salesforce",
  description: "Accounts and deals",
  category: "productivity",
  needs_oauth_client: true,
  // Only an admin sets it up, for the organization.
  can_set_up_personally: false,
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
  mockUserLoading = false;
  mockGlobalHolder = false;
  mockCreateOnly = false;
  mockScopedCreate = false;
  window.history.replaceState(null, "", "/app/customize/integrations");
});
afterEach(() => {
  jest.restoreAllMocks();
  mockLoadPage.mockClear();
});

/** The region of a section, by its heading. */
async function findSection(name: string): Promise<HTMLElement> {
  return screen.findByRole("region", { name });
}

/** The names of the rows in a region, in their order. */
function rowNames(region: HTMLElement, names: readonly string[]): string[] {
  return within(region)
    .getAllByText(new RegExp(`^(${names.join("|")})$`))
    .map((element) => element.textContent ?? "");
}

const expired = makeMemberIntegration({
  id: 31,
  name: "Salesforce",
  access: makeAccess({ reason: "sign_in_expired" }),
});
const personalUnfinished = makeMemberIntegration({
  id: 32,
  name: "Side Project",
  created_by_you: true,
  private_to_you: true,
  server_url: "https://mcp.side.dev/mcp",
});
const requiredShared = makeMemberIntegration({
  id: 33,
  name: "Warehouse",
  auth_mode: "shared",
  status: connected,
  access: makeAccess({ state: "connected", reason: null, required: true }),
});

test("Your integrations holds what works or worked, needs-you first; From your organization holds the rest; From Onyx the catalog", async () => {
  mockFetch({
    "/api/integrations": [
      ...integrations,
      expired,
      personalUnfinished,
      requiredShared,
    ],
    "/api/integrations/catalog": [NOTION_ENTRY],
  });
  render(<CustomizeIntegrationsPage />);

  const yours = await findSection(sections.yours);
  expect(
    rowNames(yours, ["Asana", "Salesforce", "Side Project", "Warehouse"])
  ).toEqual(["Salesforce", "Side Project", "Asana", "Warehouse"]);
  const organization = screen.getByRole("region", {
    name: sections.organization,
  });
  expect(rowNames(organization, ["Box", "Canva"])).toEqual(["Box", "Canva"]);
  const onyx = screen.getByRole("region", { name: sections.onyx });
  expect(within(onyx).getByText("Notion")).toBeInTheDocument();
  expect(
    yours.compareDocumentPosition(organization) &
      Node.DOCUMENT_POSITION_FOLLOWING
  ).toBeTruthy();
  expect(
    organization.compareDocumentPosition(onyx) &
      Node.DOCUMENT_POSITION_FOLLOWING
  ).toBeTruthy();
  // No Discover and Created by you filters.
  expect(
    screen.queryByRole("link", { name: "Created by you" })
  ).not.toBeInTheDocument();
});

test("a row's line names its source only where the heading does not, and the states that matter", async () => {
  mockFetch({
    "/api/integrations": [
      ...integrations,
      expired,
      personalUnfinished,
      requiredShared,
    ],
    "/api/integrations/catalog": [NOTION_ENTRY],
  });
  render(<CustomizeIntegrationsPage />);

  const org = placementCopy.source.organization;
  expect(
    within(await findCard("Salesforce")).getByText(
      `${org} · ${placementCopy.notes.signInExpired}`
    )
  ).toBeVisible();
  expect(
    within(await findCard("Warehouse")).getByText(
      `${org} · ${messages.customize.catalog.state.required}`
    )
  ).toBeVisible();
  expect(
    within(await findCard("Side Project")).getByText(
      `${placementCopy.source.you} · ${placementCopy.notes.notSignedIn}`
    )
  ).toBeVisible();
  expect(within(await findCard("Asana")).getByText(org)).toBeVisible();
  // Under From your organization and From Onyx, the heading says it.
  expect(within(await findCard("Box")).queryByText(org)).toBeNull();
  expect(
    within(await findCard("Notion")).queryByText(placementCopy.source.onyx)
  ).toBeNull();
});

test("Reconnect and Finish setup are labeled; Connect is a plus named for the integration", async () => {
  mockFetch({
    "/api/integrations": [...integrations, expired, personalUnfinished],
    "/api/integrations/catalog": [NOTION_ENTRY],
  });
  render(<CustomizeIntegrationsPage />);

  expect(
    within(await findCard("Salesforce")).getByRole("button", {
      name: placementCopy.actions.reconnect,
    })
  ).toBeVisible();
  expect(
    within(await findCard("Side Project")).getByRole("button", {
      name: placementCopy.actions.finishSetup,
    })
  ).toBeVisible();
  const connect = within(await findCard("Box")).getByRole("button", {
    name: "Connect Box",
  });
  expect(connect).not.toHaveTextContent(/\S/);
  expect(
    within(await findCard("Notion")).getByRole("button", {
      name: "Connect Notion",
    })
  ).toBeInTheDocument();
});

test("Connect on an integration that needs no sign-in turns it on in one click", async () => {
  const fetchMock = mockFetch({
    "/api/integrations": integrations,
    "/api/integrations/catalog": [],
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

test("Connect on a From Onyx entry with one app sets it up and signs in from the click", async () => {
  mockCreateOnly = true;
  const events: string[] = [];
  const { tab, open } = mockSignInTab(events);
  const fetchMock = mockFetch({
    "/api/integrations": integrations,
    "/api/integrations/catalog": [NOTION_ENTRY],
    "POST /api/integrations": () => {
      events.push("create");
      return makeDetail({ id: 14, name: "Notion" });
    },
    "POST /api/integrations/14/oauth/start": () => {
      events.push("start");
      return { authorization_url: AUTHORIZATION_URL };
    },
  });
  render(<CustomizeIntegrationsPage />);

  await user().click(
    await screen.findByRole("button", { name: "Connect Notion" })
  );

  await waitFor(() => expect(tab.location.href).toBe(AUTHORIZATION_URL));
  // A popup blocker allows only a tab opened inside the click.
  expect(open).toHaveBeenCalledWith("about:blank", "_blank");
  expect(events).toEqual(["open", "create", "start"]);
  expect(requestBody(fetchMock, "POST", "/api/integrations")).toMatchObject({
    name: "Notion",
    auth_mode: "individual",
    auth_method: "oauth2",
    config: {
      catalog_key: "notion",
      products: [{ key: "notion", enabled: true }],
    },
  });
  await waitFor(() =>
    expect(window.location.pathname).toBe("/app/customize/integrations/14")
  );
});

test("while one From Onyx entry connects, every catalog Connect waits", async () => {
  mockCreateOnly = true;
  mockSignInTab([]);
  let finish: (body: unknown) => void = () => undefined;
  mockFetch({
    "/api/integrations": integrations,
    "/api/integrations/catalog": [
      NOTION_ENTRY,
      { ...NOTION_ENTRY, key: "linear", name: "Linear" },
    ],
    "POST /api/integrations": () =>
      new Promise((resolve) => {
        finish = resolve;
      }),
  });
  render(<CustomizeIntegrationsPage />);

  await user().click(
    await screen.findByRole("button", { name: "Connect Notion" })
  );

  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "Connect Linear" })
    ).toBeDisabled()
  );
  expect(screen.getByRole("button", { name: "Connect Notion" })).toBeDisabled();
  finish(new Response("{}", { status: 500 }));
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "Connect Linear" })).toBeEnabled()
  );
});

test("Connect on a From Onyx entry with apps to choose, and a click on any row, open the personal setup", async () => {
  mockCreateOnly = true;
  const workspace = {
    ...NOTION_ENTRY,
    key: "google_workspace",
    name: "Google Workspace",
    products: [
      { ...NOTION_ENTRY.products[0]!, key: "gmail", name: "Gmail" },
      { ...NOTION_ENTRY.products[0]!, key: "docs", name: "Docs" },
    ],
  };
  const fetchMock = mockFetch({
    "/api/integrations": integrations,
    "/api/integrations/catalog": [NOTION_ENTRY, workspace],
  });
  const first = render(<CustomizeIntegrationsPage />);
  const u = user();

  await u.click(
    await screen.findByRole("button", { name: "Connect Google Workspace" })
  );
  await waitFor(() =>
    expect(window.location.pathname).toBe("/app/customize/integrations/new")
  );
  expect(window.location.search).toBe("?catalog=google_workspace");
  expect(
    fetchMock.mock.calls.some(
      ([input, init]) =>
        String(input).endsWith("/api/integrations") && init?.method === "POST"
    )
  ).toBe(false);

  // The click left the list, so the row is checked on a new list.
  first.unmount();
  window.history.replaceState(null, "", "/app/customize/integrations");
  render(<CustomizeIntegrationsPage />);
  expect(
    within(await findCard("Notion")).getByRole("link", { name: "Notion" })
  ).toHaveAttribute("href", "/app/customize/integrations/new?catalog=notion");
});

test("From Onyx hides entries that the user could only request, and entries whose app already signs the user in as themself", async () => {
  mockFetch({
    "/api/integrations": [
      // The organization's Linear signs each user in as themself.
      makeMemberIntegration({ id: 40, name: "Linear", catalog_key: "linear" }),
      // The organization's Notion uses one shared account.
      makeMemberIntegration({
        id: 41,
        name: "Team Notion",
        catalog_key: "notion",
        auth_mode: "shared",
      }),
      // The organization's Asana waits for its admin.
      makeMemberIntegration({
        id: 42,
        name: "Team Asana",
        catalog_key: "asana",
        access: makeAccess({ state: "not_available", reason: "not_set_up" }),
      }),
    ],
    "/api/integrations/catalog": [
      NOTION_ENTRY,
      SALESFORCE_ENTRY,
      { ...NOTION_ENTRY, key: "linear", name: "Linear" },
      { ...NOTION_ENTRY, key: "asana", name: "Asana" },
    ],
  });
  render(<CustomizeIntegrationsPage />);

  const onyx = await findSection(sections.onyx);
  expect(rowNames(onyx, ["Asana", "Linear", "Notion", "Salesforce"])).toEqual([
    "Asana",
    "Notion",
  ]);
});

test("an Onyx login without a working Onyx sign-in says to sign in with SSO, as an error, with no Connect", async () => {
  const sso =
    "This integration uses your single sign-on. Sign out of Onyx and sign in again with SSO to use it.";
  const serverReason =
    "Sign in to Onyx with single sign-on to use this integration.";
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({
        id: 5,
        name: "Wiki",
        auth_method: "onyx_login",
        status: {
          state: "not_connected",
          reason: serverReason,
          uses_organization_connection: false,
        },
        access: makeAccess({
          reason: "onyx_login_unavailable",
          message: serverReason,
        }),
      }),
    ],
    "/api/integrations/catalog": [],
  });
  render(<CustomizeIntegrationsPage />);

  const card = within(await findCard("Wiki"));
  expect(card.getByText(sso)).toHaveClass("text-status-error-05");
  expect(card.queryByText(serverReason)).not.toBeInTheDocument();
  expect(
    card.queryByRole("button", { name: "Connect Wiki" })
  ).not.toBeInTheDocument();
});

test("an org setup that the admin has not finished is not listed, also for a manager", async () => {
  mockGlobalHolder = true;
  mockFetch({
    "/api/integrations": [
      ...integrations,
      makeMemberIntegration({
        id: 6,
        name: "Vault Mirror",
        auth_mode: "shared",
        auth_method: "api_key",
        access: makeAccess({
          state: "not_available",
          reason: "not_set_up",
          user_choice: null,
          user_enabled: false,
          can_manage: true,
        }),
      }),
    ],
    "/api/integrations/catalog": [],
  });
  render(<CustomizeIntegrationsPage />);

  await findCard("Asana");
  expect(screen.queryByText("Vault Mirror")).not.toBeInTheDocument();
});

test("Disconnect in the row menu sends one request that deletes the user's sign-in", async () => {
  const fetchMock = mockFetch({
    "/api/integrations": integrations,
    "/api/integrations/catalog": [],
    "DELETE /api/integrations/1/connection": integrations[0],
  });
  render(<CustomizeIntegrationsPage />);

  const asana = await findCard("Asana");
  const u = user();
  await u.click(
    within(asana).getByRole("button", { name: "More actions for Asana" })
  );
  // A member who does not manage it gets no admin link, and the
  // organization's integration has no Delete.
  expect(
    screen.queryByRole("menuitem", {
      name: messages.customize.detail.header.manageInAdmin,
    })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("menuitem", { name: "Delete" })
  ).not.toBeInTheDocument();
  await u.click(
    screen.getByRole("menuitem", { name: connectionCopy.disconnect.label })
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
});

test("a manager gets Manage in Admin for the organization's integration and Move to organization for their own", async () => {
  mockGlobalHolder = true;
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({
        id: 50,
        name: "Docs",
        status: connected,
        access: makeAccess({
          state: "connected",
          reason: null,
          can_manage: true,
        }),
      }),
      makeMemberIntegration({
        id: 51,
        name: "Reports",
        created_by_you: true,
        private_to_you: true,
        status: connected,
        access: makeAccess({
          state: "connected",
          reason: null,
          can_manage: true,
        }),
      }),
    ],
    "/api/integrations/catalog": [],
  });
  render(<CustomizeIntegrationsPage />);
  const u = user();

  await u.click(
    within(await findCard("Docs")).getByRole("button", {
      name: "More actions for Docs",
    })
  );
  expect(
    screen.queryByRole("menuitem", {
      name: messages.skills.modals.share.moveButton.label,
    })
  ).not.toBeInTheDocument();
  await u.click(
    screen.getByRole("menuitem", {
      name: messages.customize.detail.header.manageInAdmin,
    })
  );
  await waitFor(() =>
    expect(window.location.pathname).toBe("/admin/integrations/50")
  );

  window.history.replaceState(null, "", "/app/customize/integrations");
  await u.click(
    within(await findCard("Reports")).getByRole("button", {
      name: "More actions for Reports",
    })
  );
  expect(
    screen.queryByRole("menuitem", {
      name: messages.customize.detail.header.manageInAdmin,
    })
  ).not.toBeInTheDocument();
  await u.click(
    screen.getByRole("menuitem", {
      name: messages.skills.modals.share.moveButton.label,
    })
  );
  await waitFor(() =>
    expect(window.location.pathname).toBe("/admin/integrations/51")
  );
  expect(window.location.search).toBe("?tab=configuration&section=access");
});

test("a Required integration the user has not connected is in From your organization, says Required and offers Connect", async () => {
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({
        id: 34,
        name: "Ledger",
        access: makeAccess({ required: true, user_choice: null }),
      }),
    ],
    "/api/integrations/catalog": [],
  });
  render(<CustomizeIntegrationsPage />);

  const organization = await findSection(sections.organization);
  const card = await findCard("Ledger");
  expect(organization).toContainElement(card);
  const row = within(card);
  expect(
    row.getByText(messages.customize.catalog.state.required)
  ).toBeVisible();
  expect(
    row.getByRole("button", { name: "Connect Ledger" })
  ).toBeInTheDocument();
});

test("a connected Required integration has only its menu, which says why it stays connected", async () => {
  mockFetch({
    "/api/integrations": [requiredShared],
    "/api/integrations/catalog": [],
  });
  render(<CustomizeIntegrationsPage />);

  expect(
    within(await findCard("Warehouse")).getAllByRole("button")
  ).toHaveLength(1);
});

test("Show all opens the section's page, and the Your integrations page splits Active and Not active", async () => {
  const many = Array.from({ length: 9 }, (_, index) =>
    makeMemberIntegration({
      id: 100 + index,
      name: `Org ${index}`,
    })
  );
  mockFetch({
    "/api/integrations": [...integrations, expired, ...many],
    "/api/integrations/catalog": [],
  });
  const { unmount } = render(<CustomizeIntegrationsPage />);

  const organization = await findSection(sections.organization);
  expect(
    within(organization).getByRole("link", { name: placementCopy.showAll })
  ).toHaveAttribute("href", "/app/customize/integrations?section=organization");
  expect(
    within(await findSection(sections.yours)).queryByRole("link", {
      name: placementCopy.showAll,
    })
  ).not.toBeInTheDocument();
  unmount();

  window.history.replaceState(
    null,
    "",
    "/app/customize/integrations?section=yours"
  );
  render(<CustomizeIntegrationsPage />);
  const active = await findSection(placementCopy.active);
  expect(within(active).getByText("Asana")).toBeInTheDocument();
  const notActive = screen.getByRole("region", {
    name: placementCopy.notActive,
  });
  expect(within(notActive).getByText("Salesforce")).toBeInTheDocument();
  expect(screen.queryByText("Box")).not.toBeInTheDocument();
});

test("a search lists the matches of every section with their source", async () => {
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({ id: 60, name: "Docs Wiki" }),
      makeMemberIntegration({
        id: 61,
        name: "Team Wiki",
        status: connected,
        access: makeAccess({ state: "connected", reason: null }),
      }),
      makeMemberIntegration({ id: 62, name: "Tracker" }),
    ],
    "/api/integrations/catalog": [
      { ...NOTION_ENTRY, name: "Wiki Pages", key: "wiki" },
    ],
  });
  window.history.replaceState(null, "", "/app/customize/integrations?q=wiki");
  render(<CustomizeIntegrationsPage />);

  expect(await findCard("Docs Wiki")).toBeVisible();
  expect(await findCard("Team Wiki")).toBeVisible();
  expect(await findCard("Wiki Pages")).toBeVisible();
  expect(screen.queryByText("Tracker")).not.toBeInTheDocument();
  expect(screen.queryByRole("region")).not.toBeInTheDocument();
  // With no heading, the line names the source.
  expect(
    within(await findCard("Docs Wiki")).getByText(
      placementCopy.source.organization
    )
  ).toBeVisible();
});

// The member route refuses a group manager with create:integrations only
// for their groups.
test.each([
  [
    "a member with only create:integrations gets",
    () => (mockCreateOnly = true),
    true,
  ],
  [
    "a group manager of create:integrations gets no",
    () => (mockScopedCreate = true),
    false,
  ],
])("%s Add", async (_, grant, shown) => {
  grant();
  mockFetch({
    "/api/integrations": integrations,
    "/api/integrations/catalog": [],
  });
  render(<CustomizeIntegrationsPage />);
  expect(await screen.findByText("Asana")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: addCopy.label }) !== null).toBe(
    shown
  );
});

test("Add holds MCP server and Custom API; the catalog is From Onyx", async () => {
  mockCreateOnly = true;
  mockFetch({
    "/api/integrations": integrations,
    "/api/integrations/catalog": [NOTION_ENTRY],
  });
  render(<CustomizeIntegrationsPage />);
  const u = user();
  await findCard("Notion");

  await u.click(screen.getByRole("button", { name: addCopy.label }));
  const items = await screen.findAllByRole("menuitem");
  expect(items.map((item) => item.textContent)).toEqual([
    expect.stringContaining(addCopy.menu.mcpServer),
    expect.stringContaining(addCopy.menu.customApi),
  ]);
  expect(
    screen.getByRole("menuitem", { name: new RegExp(addCopy.menu.customApi) })
  ).toHaveAttribute("href", "/app/customize/integrations/new?kind=api");
});

test("Browse the directory in Customize lists only the apps that the user can connect as their own, each with Connect", async () => {
  mockCreateOnly = true;
  window.history.replaceState(
    null,
    "",
    "/app/customize/integrations/new?browse=1"
  );
  const fetchMock = mockFetch({
    "/api/integrations": [
      makeMemberIntegration({
        id: 8,
        name: "My Notion",
        catalog_key: "notion",
        created_by_you: true,
      }),
      // Someone else added this one, so its entry has no Added badge.
      makeMemberIntegration({
        id: 9,
        name: "Team Linear",
        catalog_key: "linear",
      }),
    ],
    "/api/integrations/catalog": [
      NOTION_ENTRY,
      SALESFORCE_ENTRY,
      { ...NOTION_ENTRY, key: "linear", name: "Linear" },
    ],
  });
  render(<CustomizeIntegrationsPage />);

  const setUp = await screen.findByRole("link", { name: "Connect Notion" });
  expect(setUp).toHaveTextContent(connectionCopy.connect.label);
  expect(screen.queryByText("Set up")).not.toBeInTheDocument();
  expect(setUp).toHaveAttribute(
    "href",
    "/app/customize/integrations/new?catalog=notion"
  );
  expect(
    screen.getAllByText(messages.admin.integrations.catalog.added)
  ).toHaveLength(1);
  expect(
    screen.getByRole("link", { name: "Connect Linear" })
  ).toBeInTheDocument();
  expect(screen.queryByText("Salesforce")).not.toBeInTheDocument();
  expect(
    fetchMock.mock.calls.some(([url]) => String(url).startsWith("/api/admin/"))
  ).toBe(false);
});

test("a user who cannot add integrations and opens the add page goes to the list and reads why once", async () => {
  mockScopedCreate = true;
  window.history.replaceState(null, "", "/app/customize/integrations/new");
  const refused = jest.spyOn(toast, "error");
  mockFetch({
    "/api/integrations": integrations,
    "/api/integrations/catalog": [],
  });
  render(
    <StrictMode>
      <CustomizeIntegrationsPage />
    </StrictMode>
  );
  await waitFor(() =>
    expect(window.location.pathname).toBe("/app/customize/integrations")
  );
  expect(refused).toHaveBeenCalled();
  // Strict Mode runs the effect twice: each call replaces the same toast.
  for (const call of refused.mock.calls) {
    expect(call).toEqual([
      messages.customize.integrations.cannotAdd,
      { id: "customize-cannot-add" },
    ]);
  }
});

test("Customize shows no catalog entry that only an admin sets up, also to an admin", async () => {
  mockGlobalHolder = true;
  mockFetch({
    "/api/integrations": integrations,
    "/api/integrations/catalog": [NOTION_ENTRY, SALESFORCE_ENTRY],
  });
  render(<CustomizeIntegrationsPage />);

  expect(await findCard("Notion")).toBeVisible();
  expect(screen.queryByText("Salesforce")).not.toBeInTheDocument();
  expect(
    screen.getByRole("link", {
      name: "Manage integrations for your organization",
    })
  ).toHaveAttribute("href", "/admin/integrations");
});

test("a row without a description shows its kind, not its host", async () => {
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({
        id: 8,
        name: "Docs Server",
        description: null,
        server_url: "https://mcp.example.com/mcp",
        status: connected,
        access: makeAccess({ state: "connected", reason: null }),
      }),
    ],
    "/api/integrations/catalog": [],
  });
  render(<CustomizeIntegrationsPage />);

  const server = await findCard("Docs Server");
  expect(within(server).getByText("MCP")).toBeVisible();
  expect(within(server).queryByText(/mcp\.example\.com/)).toBeNull();
});

const setupCopy = messages.admin.integrations.catalog;

/** A blank tab that records each step of the sign-in in `events`. */
function mockSignInTab(events: string[]) {
  const tab = {
    closed: false,
    close: jest.fn(),
    location: { href: "" },
    sessionStorage: { setItem: jest.fn() },
  };
  const open = jest.spyOn(window, "open").mockImplementation(() => {
    events.push("open");
    return tab as never;
  });
  return { tab, open };
}

test.each([
  ["a member", () => (mockCreateOnly = true), "Only you can use it."],
  [
    "an admin",
    () => (mockGlobalHolder = true),
    "Only you can use it. You can share it later.",
  ],
])(
  "%s connects a catalog entry as their own in one step, through the member routes",
  async (_, grant, personal) => {
    grant();
    window.history.replaceState(
      null,
      "",
      "/app/customize/integrations/new?catalog=notion"
    );
    const events: string[] = [];
    const { tab, open } = mockSignInTab(events);
    const fetchMock = mockFetch({
      "/api/integrations": [],
      "/api/integrations/catalog": [NOTION_ENTRY],
      "POST /api/integrations": () => {
        events.push("create");
        return makeDetail({ id: 14, name: "Notion" });
      },
      "POST /api/integrations/14/oauth/start": () => {
        events.push("start");
        return { authorization_url: AUTHORIZATION_URL };
      },
    });
    render(<CustomizeIntegrationsPage />);

    expect(
      await screen.findByText(
        messages.plugins.member.connection.connect.ariaLabel.replace(
          "{name}",
          "Notion"
        )
      )
    ).toBeVisible();
    expect(screen.getByText(personal)).toBeVisible();
    // The card says how the user signs in. No name, no access choice and no
    // server URLs.
    expect(
      screen.getByText(setupCopy.ownSignIn.replaceAll("{name}", "Notion"))
    ).toBeVisible();
    expect(
      screen.queryByRole("textbox", {
        name: messages.admin.integrations.add.name.title,
      })
    ).not.toBeInTheDocument();
    expect(screen.queryByRole("radio")).not.toBeInTheDocument();
    expect(
      screen.queryByText(messages.admin.integrations.access.title)
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText(messages.admin.integrations.add.advanced)
    ).not.toBeInTheDocument();

    await user().click(
      screen.getByRole("button", {
        name: messages.admin.credentials.oauth.signIn.title.replace(
          "{source}",
          "Notion"
        ),
      })
    );

    await waitFor(() =>
      expect(window.location.pathname).toBe("/app/customize/integrations/14")
    );
    await waitFor(() => expect(tab.location.href).toBe(AUTHORIZATION_URL));
    // A popup blocker allows only a tab opened inside the click.
    expect(open).toHaveBeenCalledTimes(1);
    expect(open).toHaveBeenCalledWith("about:blank", "_blank");
    expect(events).toEqual(["open", "create", "start"]);
    const body = requestBody(fetchMock, "POST", "/api/integrations");
    expect(body).toMatchObject({
      name: "Notion",
      auth_mode: "individual",
      auth_method: "oauth2",
      oauth_client: { provider_mode: "discovery", client_id: null },
      config: { shape: "mcp_server", catalog_key: "notion" },
    });
    expect(body).not.toHaveProperty("state");
    expect(
      requestBody(fetchMock, "POST", "/api/integrations/14/oauth/start")
    ).toEqual({
      organization: false,
      return_path: "/app/customize/integrations/14",
    });
    expect(
      fetchMock.mock.calls.some(([input]) =>
        String(input).includes("/api/admin")
      )
    ).toBe(false);
  }
);

test("a personal setup of an app with more than one app adds only the chosen apps, and an app that needs an organization OAuth app is unavailable", async () => {
  mockCreateOnly = true;
  window.history.replaceState(
    null,
    "",
    "/app/customize/integrations/new?catalog=google_workspace"
  );
  mockSignInTab([]);
  const product = (key: string, name: string, allowed: boolean) => ({
    key,
    name,
    url: `https://${key}mcp.googleapis.com/mcp/v1`,
    default_on: true,
    allowed,
    reason: allowed ? null : ("needs_own_client" as const),
  });
  const fetchMock = mockFetch({
    "/api/integrations": [],
    "/api/integrations/catalog": [
      {
        ...NOTION_ENTRY,
        key: "google_workspace",
        name: "Google Workspace",
        needs_oauth_client: true,
        onyx_client_available: true,
        products: [
          product("gmail", "Gmail", true),
          product("docs", "Docs", true),
          product("drive", "Drive", false),
        ],
      },
    ],
    "POST /api/integrations": makeDetail({ id: 14, name: "Google Workspace" }),
    "POST /api/integrations/14/oauth/start": {
      authorization_url: AUTHORIZATION_URL,
    },
  });
  render(<CustomizeIntegrationsPage />);
  const u = user();

  await u.click(await screen.findByRole("button", { name: /2 apps/ }));
  const drive = await screen.findByRole("checkbox", { name: "Drive" });
  expect(drive).toHaveAttribute("aria-disabled", "true");
  expect(
    screen.getByText(setupCopy.products.needsAdminClient)
  ).toBeInTheDocument();
  await u.click(screen.getByRole("checkbox", { name: "Docs" }));
  await u.click(
    screen.getByRole("button", {
      name: messages.admin.credentials.oauth.signIn.title.replace(
        "{source}",
        "Google Workspace"
      ),
    })
  );

  await waitFor(() =>
    expect(requestBody(fetchMock, "POST", "/api/integrations")).toMatchObject({
      config: {
        catalog_key: "google_workspace",
        products: [
          { key: "gmail", enabled: true },
          { key: "docs", enabled: false },
          { key: "drive", enabled: false },
        ],
      },
    })
  );
});

// The integration's page reads its actions before the sign-in ends.
function ActionCount({ id }: { id: number }) {
  const { data } = useMemberActionPolicies(id);
  return <output aria-label="actions">{data?.actions.length ?? "none"}</output>;
}

test("a finished personal sign-in reloads the integration's actions", async () => {
  mockCreateOnly = true;
  window.history.replaceState(
    null,
    "",
    "/app/customize/integrations/new?catalog=notion"
  );
  const { tab } = mockSignInTab([]);
  let signedIn = false;
  mockFetch({
    "/api/integrations": [],
    "/api/integrations/catalog": [NOTION_ENTRY],
    "POST /api/integrations": makeDetail({ id: 14, name: "Notion" }),
    "POST /api/integrations/14/oauth/start": {
      authorization_url: AUTHORIZATION_URL,
    },
    "/api/action-policies/integration/14": () => ({
      users_can_save_always_allow: false,
      actions: signedIn ? [{ id: 1 }] : [],
    }),
  });
  render(
    <>
      <CustomizeIntegrationsPage />
      <ActionCount id={14} />
    </>
  );
  await user().click(
    await screen.findByRole("button", {
      name: messages.admin.credentials.oauth.signIn.title.replace(
        "{source}",
        "Notion"
      ),
    })
  );
  await waitFor(() => expect(tab.location.href).toBe(AUTHORIZATION_URL));
  expect(screen.getByRole("status", { name: "actions" })).toHaveTextContent(
    "0"
  );

  signedIn = true;
  window.dispatchEvent(
    new MessageEvent("message", {
      origin: window.location.origin,
      source: tab as never,
      data: { type: "onyx:oauth-complete", state: "attempt-1", ok: true },
    })
  );

  await waitFor(() =>
    expect(screen.getByRole("status", { name: "actions" })).toHaveTextContent(
      "1"
    )
  );
});

test("a failed setup closes the sign-in tab, shows the error and lets the user try again", async () => {
  mockCreateOnly = true;
  window.history.replaceState(
    null,
    "",
    "/app/customize/integrations/new?catalog=notion"
  );
  const { tab } = mockSignInTab([]);
  const fetchMock = mockFetch({
    "/api/integrations": [],
    "/api/integrations/catalog": [NOTION_ENTRY],
    "POST /api/integrations": () =>
      new Response(JSON.stringify({ detail: "The vendor is down." }), {
        status: 502,
      }),
  });
  render(<CustomizeIntegrationsPage />);
  const signIn = await screen.findByRole("button", {
    name: messages.admin.credentials.oauth.signIn.title.replace(
      "{source}",
      "Notion"
    ),
  });

  await user().click(signIn);

  expect(await screen.findByText("The vendor is down.")).toBeVisible();
  expect(tab.close).toHaveBeenCalled();
  expect(signIn).toBeEnabled();
  expect(window.location.pathname).toBe("/app/customize/integrations/new");
  expect(
    fetchMock.mock.calls.some(([input]) => String(input).includes("/oauth/"))
  ).toBe(false);
});

test.each([
  [
    "Ask an admin for an entry that needs an organization OAuth app",
    false,
    messages.admin.integrations.catalog.askAdmin.replace(
      "{name}",
      "Salesforce"
    ),
  ],
  // Onyx's own client is there, so only the missing permission refuses it.
  [
    "Cannot set up when Onyx has its own OAuth app",
    true,
    messages.admin.integrations.catalog.cannotSetUp,
  ],
])("a refused member gets %s", async (_, onyxClient, message) => {
  mockCreateOnly = true;
  window.history.replaceState(
    null,
    "",
    "/app/customize/integrations/new?catalog=salesforce"
  );
  mockFetch({
    "/api/integrations": [],
    "/api/integrations/catalog": [
      {
        ...SALESFORCE_ENTRY,
        can_set_up: false,
        onyx_client_available: onyxClient,
      },
    ],
  });
  render(<CustomizeIntegrationsPage />);

  expect(await screen.findByText(message)).toBeVisible();
  expect(screen.queryByText(/failed to load/)).not.toBeInTheDocument();
  // The title says what the user can do, not "Set up".
  expect(
    screen.getByRole("heading", {
      name: setupCopy.refused.title.replace("{name}", "Salesforce"),
    })
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: setupCopy.refused.openAdmin })
  ).not.toBeInTheDocument();
  await user().click(
    screen.getByRole("button", { name: setupCopy.refused.back })
  );
  await waitFor(() =>
    expect(window.location.pathname).toBe("/app/customize/integrations")
  );
});

test("a manager who cannot add it as their own opens its setup in the Admin panel", async () => {
  mockGlobalHolder = true;
  window.history.replaceState(
    null,
    "",
    "/app/customize/integrations/new?catalog=salesforce"
  );
  mockFetch({
    "/api/integrations": [],
    "/api/integrations/catalog": [
      { ...SALESFORCE_ENTRY, can_set_up: true, can_set_up_personally: false },
    ],
  });
  render(<CustomizeIntegrationsPage />);

  expect(
    await screen.findByRole("heading", {
      name: setupCopy.refused.inAdminTitle.replace("{name}", "Salesforce"),
    })
  ).toBeVisible();
  await user().click(
    screen.getByRole("button", { name: setupCopy.refused.openAdmin })
  );
  await waitFor(() =>
    expect(window.location.pathname).toBe("/admin/integrations/new")
  );
  expect(window.location.search).toBe("?catalog=salesforce");
});

test.each([
  [
    "fails to load",
    () => {
      throw new Error("boom");
    },
  ],
  ["is still loading", () => new Promise<never>(() => {})],
])("a catalog that %s leaves out only From Onyx", async (_, catalogRoute) => {
  mockGlobalHolder = true;
  mockFetch({
    "/api/integrations": integrations,
    "/api/integrations/catalog": catalogRoute,
  });
  render(<CustomizeIntegrationsPage />);

  for (const name of ["Asana", "Box", "Canva"])
    expect(await findCard(name)).toBeVisible();
  expect(
    screen.queryByText(messages.customize.integrations.loadFailed)
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("region", { name: sections.onyx })
  ).not.toBeInTheDocument();
});

test("integrations that fail to load show the load error", async () => {
  mockFetch({
    "/api/integrations": () => {
      throw new Error("boom");
    },
    "/api/integrations/catalog": [NOTION_ENTRY],
  });
  render(<CustomizeIntegrationsPage />);

  expect(
    await screen.findByText(messages.customize.integrations.loadFailed)
  ).toBeVisible();
});

test("a search with no match says so and can be cleared", async () => {
  mockFetch({
    "/api/integrations": integrations,
    "/api/integrations/catalog": [],
  });
  const u = user();
  render(<CustomizeIntegrationsPage />);
  await findCard("Box");

  await u.type(screen.getByRole("searchbox"), "zzzz");
  expect(screen.getByText("No matching integrations")).toBeVisible();

  await u.click(screen.getByRole("button", { name: "Clear search" }));
  expect(await findCard("Box")).toBeVisible();
});

test("Disconnect in the row menu of an integration that a plugin uses asks first and names the plugin", async () => {
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({
        id: 1,
        name: "Asana",
        status: connected,
        access: makeAccess({ state: "connected", reason: null }),
        used_by_plugins: ["tracker"],
      }),
    ],
    "/api/integrations/catalog": [],
  });
  render(<CustomizeIntegrationsPage />);

  await user().click(
    within(await findCard("Asana")).getByRole("button", {
      name: "More actions for Asana",
    })
  );
  const disconnect = screen.getByRole("menuitem", {
    name: connectionCopy.disconnect.label,
  });
  expect(disconnect).not.toHaveAttribute("aria-disabled", "true");
  await user().click(disconnect);
  expect(
    within(
      await screen.findByRole("dialog", { name: "Disconnect Asana?" })
    ).getByText(
      "tracker uses Asana. It may not work as expected until you connect it again."
    )
  ).toBeVisible();
});

test("the user's own private integration that was never signed in shows only Finish setup; Delete is on its page", async () => {
  mockCreateOnly = true;
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({
        id: 4,
        name: "Reports",
        created_by_you: true,
        private_to_you: true,
      }),
    ],
    "/api/integrations/catalog": [],
  });
  render(<CustomizeIntegrationsPage />);

  const card = within(await findCard("Reports"));
  expect(
    card.getByRole("button", { name: placementCopy.actions.finishSetup })
  ).toBeVisible();
  expect(
    card.queryByRole("button", { name: "More actions for Reports" })
  ).not.toBeInTheDocument();
});

test.each([["connected", true]])(
  "the user's own private %s integration has Delete in its row menu",
  async (_label, isConnected) => {
    mockCreateOnly = true;
    const fetchMock = mockFetch({
      "/api/integrations": [
        makeMemberIntegration({
          id: 4,
          name: "Reports",
          created_by_you: true,
          private_to_you: true,
          ...(isConnected && {
            status: connected,
            access: makeAccess({ state: "connected", reason: null }),
          }),
        }),
      ],
      "/api/integrations/catalog": [],
      "DELETE /api/integrations/4": null,
    });
    render(<CustomizeIntegrationsPage />);

    const card = within(await findCard("Reports"));
    // One that is not connected keeps Finish setup.
    expect(
      card.queryByRole("button", {
        name: placementCopy.actions.finishSetup,
      }) !== null
    ).toBe(!isConnected);
    const u = user();
    await u.click(
      card.getByRole("button", { name: "More actions for Reports" })
    );
    expect(
      screen.queryByRole("menuitem", {
        name: connectionCopy.disconnect.label,
      }) !== null
    ).toBe(isConnected);
    await u.click(screen.getByRole("menuitem", { name: "Delete" }));
    const dialog = within(await screen.findByRole("dialog"));
    await u.click(dialog.getByRole("button", { name: "Delete" }));
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(
          ([url, init]) =>
            String(url) === "/api/integrations/4" && init?.method === "DELETE"
        )
      ).toBe(true)
    );
  }
);

test("the add page sends a user who cannot add integrations to the list", async () => {
  mockFetch({ "/api/integrations": integrations });
  window.history.replaceState(null, "", "/app/customize/integrations/new");
  render(<CustomizeIntegrationsPage />);
  await waitFor(() =>
    expect(window.location.pathname).toBe("/app/customize/integrations")
  );
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
});

test("in Your integrations, Reconnect takes the place of the menu, and a connected row shows only the menu", async () => {
  mockFetch({
    "/api/integrations": [...integrations, expired],
    "/api/integrations/catalog": [],
  });
  render(<CustomizeIntegrationsPage />);

  const salesforce = await findCard("Salesforce");
  expect(
    within(salesforce).getByRole("button", {
      name: placementCopy.actions.reconnect,
    })
  ).toBeVisible();
  expect(
    within(salesforce).queryByRole("button", {
      name: "More actions for Salesforce",
    })
  ).not.toBeInTheDocument();

  const asana = await findCard("Asana");
  expect(
    within(asana).getByRole("button", { name: "More actions for Asana" })
  ).toBeInTheDocument();
  expect(within(asana).getAllByRole("button")).toHaveLength(1);
});

test("a personal integration set up from the catalog reads From Onyx · Personal", async () => {
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({
        id: 41,
        name: "My Notion",
        catalog_key: "notion",
        server_url: null,
        created_by_you: true,
        private_to_you: true,
        status: connected,
        access: makeAccess({ state: "connected", reason: null }),
      }),
    ],
    "/api/integrations/catalog": [NOTION_ENTRY],
  });
  render(<CustomizeIntegrationsPage />);

  expect(
    within(await findCard("My Notion")).getByText("From Onyx · Personal")
  ).toBeVisible();
});

test("a personal integration the user added reads By you, without its host", async () => {
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({
        id: 42,
        name: "My Server",
        catalog_key: null,
        server_url: "https://mcp.example.com/mcp",
        created_by_you: true,
        private_to_you: true,
        status: connected,
        access: makeAccess({ state: "connected", reason: null }),
      }),
    ],
    "/api/integrations/catalog": [],
  });
  render(<CustomizeIntegrationsPage />);

  expect(
    within(await findCard("My Server")).getByText(placementCopy.source.you)
  ).toBeVisible();
});

test("a Required integration's menu has a disabled Disconnect that says the organization requires it", async () => {
  mockFetch({
    "/api/integrations": [requiredShared],
    "/api/integrations/catalog": [],
  });
  render(<CustomizeIntegrationsPage />);

  await user().click(
    within(await findCard("Warehouse")).getByRole("button", {
      name: "More actions for Warehouse",
    })
  );
  const disconnect = screen.getByRole("menuitem", {
    name: connectionCopy.disconnect.label,
  });
  expect(disconnect).toHaveAttribute("aria-disabled", "true");
  await user().hover(disconnect);
  expect(
    (
      await screen.findAllByText(
        "This integration is required by your organization."
      )
    )[0]
  ).toBeInTheDocument();
});

test("an integration URL whose id is malformed says it is not available", async () => {
  mockParams = { integrationId: "nope" };
  window.history.replaceState(null, "", "/app/customize/integrations/nope");
  mockFetch({
    "/api/integrations": integrations,
    "/api/integrations/catalog": [],
  });
  render(<CustomizeIntegrationsPage />);
  expect(
    await screen.findByText(
      "This integration is not available to you, or it was removed."
    )
  ).toBeVisible();
  mockParams = {};
});

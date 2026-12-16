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
  useUser: () => ({ isUserLoading: mockUserLoading }),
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

test("Discover lists From your organization, then From Onyx; Created by you lists the user's own", async () => {
  mockGlobalHolder = true;
  mockFetch({
    "/api/integrations": [
      ...integrations,
      makeMemberIntegration({
        id: 8,
        name: "My Server",
        created_by_you: true,
      }),
    ],
    "/api/integrations/catalog": [NOTION_ENTRY],
  });
  render(<CustomizeIntegrationsPage />);

  const organization = await screen.findByRole("region", {
    name: sections.organization,
  });
  for (const name of ["Asana", "Box", "Canva"])
    expect(within(organization).getByText(name)).toBeInTheDocument();
  const builtin = screen.getByRole("region", { name: sections.builtin });
  expect(within(builtin).getByText("Notion")).toBeInTheDocument();
  expect(
    organization.compareDocumentPosition(builtin) &
      Node.DOCUMENT_POSITION_FOLLOWING
  ).toBeTruthy();
  // The user's own integration is only under Created by you.
  expect(screen.queryByText("My Server")).not.toBeInTheDocument();
  expect(
    screen.getByRole("link", { name: catalogCopy.filters.mine })
  ).toHaveAttribute("href", "/app/customize/integrations?filter=mine");
});

test("a card of an Onyx login without a working Onyx sign-in says to sign in with SSO, as an error, with no Connect", async () => {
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

test("Created by you lists only the integrations that the user added", async () => {
  mockGlobalHolder = true;
  window.history.replaceState(
    null,
    "",
    "/app/customize/integrations?filter=mine"
  );
  mockFetch({
    "/api/integrations": [
      ...integrations,
      makeMemberIntegration({ id: 8, name: "My Server", created_by_you: true }),
    ],
    "/api/integrations/catalog": [NOTION_ENTRY],
  });
  render(<CustomizeIntegrationsPage />);

  expect(await screen.findByText("My Server")).toBeInTheDocument();
  for (const name of ["Asana", "Notion"])
    expect(screen.queryByText(name)).not.toBeInTheDocument();
});

test("Created by you shows the connected integrations first, each group by name", async () => {
  mockCreateOnly = true;
  window.history.replaceState(
    null,
    "",
    "/app/customize/integrations?filter=mine"
  );
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({ id: 21, name: "Alpha", created_by_you: true }),
      makeMemberIntegration({
        id: 22,
        name: "Zeta",
        created_by_you: true,
        status: connected,
        access: makeAccess({ state: "connected", reason: null }),
      }),
      makeMemberIntegration({ id: 23, name: "Beta", created_by_you: true }),
    ],
    "/api/integrations/catalog": [],
  });
  render(<CustomizeIntegrationsPage />);

  await findCard("Zeta");
  const titles = screen
    .getAllByText(/^(Alpha|Beta|Zeta)$/)
    .map((element) => element.textContent);
  expect(titles).toEqual(["Zeta", "Alpha", "Beta"]);
});

test("an integration that the user set up from the catalog is under Created by you, and its entry has no second card", async () => {
  mockGlobalHolder = true;
  const routes = {
    "/api/integrations": [
      makeMemberIntegration({
        id: 12,
        name: "My Notion",
        catalog_key: "notion",
        created_by_you: true,
      }),
      makeMemberIntegration({
        id: 13,
        name: "Team Notion",
        catalog_key: "notion",
      }),
    ],
    "/api/integrations/catalog": [NOTION_ENTRY],
  };
  mockFetch(routes);
  const { unmount } = render(<CustomizeIntegrationsPage />);

  const builtin = await screen.findByRole("region", { name: sections.builtin });
  expect(within(builtin).getByText("Team Notion")).toBeInTheDocument();
  expect(
    screen.queryByRole("link", { name: "Set up Notion" })
  ).not.toBeInTheDocument();
  expect(screen.queryByText("My Notion")).not.toBeInTheDocument();
  unmount();

  window.history.replaceState(
    null,
    "",
    "/app/customize/integrations?filter=mine"
  );
  mockFetch(routes);
  render(<CustomizeIntegrationsPage />);
  expect(await screen.findByText("My Notion")).toBeInTheDocument();
  for (const name of ["Team Notion", "Notion"])
    expect(screen.queryByText(name)).not.toBeInTheDocument();
});

test("a member who cannot add integrations gets no Discover and Created by you filters", async () => {
  mockFetch({
    "/api/integrations": integrations,
    "/api/integrations/catalog": [NOTION_ENTRY],
  });
  render(<CustomizeIntegrationsPage />);

  const organization = await screen.findByRole("region", {
    name: sections.organization,
  });
  expect(within(organization).getByText("Asana")).toBeInTheDocument();
  expect(
    screen.queryByRole("link", { name: catalogCopy.filters.discover })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("link", { name: catalogCopy.filters.mine })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", {
      name: messages.admin.integrations.add.label,
    })
  ).not.toBeInTheDocument();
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
  expect(
    screen.queryByRole("button", {
      name: messages.admin.integrations.add.label,
    }) !== null
  ).toBe(shown);
});

// The catalog entry point follows the per-entry rule of the catalog: an app
// that the user can set up as their own.
test.each([
  ["a member who can set up an app as their own gets", NOTION_ENTRY, true],
  [
    "a member whose apps only an admin sets up gets no",
    SALESFORCE_ENTRY,
    false,
  ],
])("%s Browse the directory in Add", async (_, entry, shown) => {
  mockCreateOnly = true;
  mockFetch({
    "/api/integrations": integrations,
    "/api/integrations/catalog": [entry],
  });
  render(<CustomizeIntegrationsPage />);
  const u = user();
  await screen.findByText("Asana");

  await u.click(
    screen.getByRole("button", { name: messages.admin.integrations.add.label })
  );
  await screen.findAllByRole("menuitem");
  const browse = screen.queryByRole("menuitem", {
    name: /^Browse the directory/,
  });
  expect(browse !== null).toBe(shown);
  if (shown)
    expect(browse).toHaveAttribute(
      "href",
      "/app/customize/integrations/new?browse=1"
    );
});

test("Browse the directory in Customize lists only the apps that the user can set up as their own", async () => {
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

  const setUp = await screen.findByRole("link", { name: "Set up Notion" });
  expect(setUp).toHaveAttribute(
    "href",
    "/app/customize/integrations/new?catalog=notion"
  );
  expect(
    screen.getAllByText(messages.admin.integrations.catalog.added)
  ).toHaveLength(1);
  expect(
    screen.getByRole("link", { name: "Set up Linear" })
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

test("From Onyx holds the integrations from the catalog, each one, and no setup card for an app it already shows", async () => {
  mockGlobalHolder = true;
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({ id: 12, name: "Notion", catalog_key: "notion" }),
      makeMemberIntegration({
        id: 13,
        name: "Notion Support",
        catalog_key: "notion",
        access: makeAccess({ state: "not_available", reason: "no_access" }),
      }),
      makeMemberIntegration({ id: 14, name: "Docs Server" }),
    ],
    "/api/integrations/catalog": [NOTION_ENTRY],
  });
  render(<CustomizeIntegrationsPage />);

  const builtin = await screen.findByRole("region", { name: sections.builtin });
  expect(within(builtin).getAllByText("Notion")).toHaveLength(1);
  expect(within(builtin).getByText("Notion Support")).toBeInTheDocument();
  expect(
    screen.queryByRole("link", { name: "Set up Notion" })
  ).not.toBeInTheDocument();
  const organization = screen.getByRole("region", {
    name: sections.organization,
  });
  expect(within(organization).getByText("Docs Server")).toBeInTheDocument();
  expect(within(organization).queryByText("Notion")).not.toBeInTheDocument();
});

test("an integration of an app that the user has no access to keeps the personal setup card", async () => {
  mockCreateOnly = true;
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({
        id: 13,
        name: "Notion Support",
        catalog_key: "notion",
        access: makeAccess({ state: "not_available", reason: "no_access" }),
      }),
    ],
    "/api/integrations/catalog": [NOTION_ENTRY],
  });
  render(<CustomizeIntegrationsPage />);

  const card = await findCard("Notion");
  expect(
    within(card).getByRole("link", { name: "Set up Notion" })
  ).toBeInTheDocument();
});

test("a member who cannot set up gets no catalog entries, only integrations", async () => {
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({ id: 12, name: "Notion", catalog_key: "notion" }),
    ],
    "/api/integrations/catalog": [
      { ...NOTION_ENTRY, can_set_up: false, can_set_up_personally: false },
    ],
  });
  render(<CustomizeIntegrationsPage />);

  const builtin = await screen.findByRole("region", { name: sections.builtin });
  expect(within(builtin).getAllByText("Notion")).toHaveLength(1);
  expect(
    screen.queryByRole("link", { name: "Set up Notion" })
  ).not.toBeInTheDocument();
});

test("Disconnect on a connected card sends one request that turns the integration off and deletes the user's sign-in", async () => {
  const fetchMock = mockFetch({
    "/api/integrations": integrations,
    "/api/integrations/catalog": [],
    "DELETE /api/integrations/1/connection": integrations[0],
  });
  render(<CustomizeIntegrationsPage />);

  const asana = await findCard("Asana");
  expect(within(asana).getByText("Connected")).toBeVisible();
  // As on a plugin card, Disconnect is in the card's "…" menu.
  expect(
    within(asana).queryByRole("button", {
      name: connectionCopy.disconnect.ariaLabel.replace("{name}", "Asana"),
    })
  ).not.toBeInTheDocument();
  const u = user();
  await u.click(
    within(asana).getByRole("button", { name: "More actions for Asana" })
  );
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
    "/api/integrations/catalog": [],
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
    "/api/integrations/catalog": [],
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
    "/api/integrations/catalog": [],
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

test("a card without a description shows its kind and host", async () => {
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
  expect(within(server).getByText("MCP · mcp.example.com")).toBeVisible();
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

test.each([
  ["a member", () => (mockCreateOnly = true)],
  ["an admin", () => (mockGlobalHolder = true)],
])(
  "the plus and the card of a catalog entry open the personal setup in Customize, for %s",
  async (_, grant) => {
    grant();
    mockFetch({
      "/api/integrations": integrations,
      "/api/integrations/catalog": [NOTION_ENTRY],
    });
    render(<CustomizeIntegrationsPage />);

    const card = await findCard("Notion");
    const setUp = "/app/customize/integrations/new?catalog=notion";
    expect(
      within(card).getByRole("link", { name: "Set up Notion" })
    ).toHaveAttribute("href", setUp);
    // The name is the card's link for the keyboard, and a click anywhere on
    // the card opens the setup, as on the other cards.
    expect(within(card).getByRole("link", { name: "Notion" })).toHaveAttribute(
      "href",
      setUp
    );
    await user().click(within(card).getByText("Pages and databases"));
    await waitFor(() =>
      expect(window.location.pathname).toBe("/app/customize/integrations/new")
    );
    expect(window.location.search).toBe("?catalog=notion");
  }
);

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
  expect(screen.getByRole("link", { name: "Privacy policy" })).toHaveAttribute(
    "href",
    "https://onyx.app/legal/privacy-policy"
  );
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
])(
  "a catalog that %s leaves out only its setup cards",
  async (_, catalogRoute) => {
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
      screen.queryByRole("region", { name: sections.builtin })
    ).not.toBeInTheDocument();
  }
);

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

test("an integration that an installed plugin needs says Used by and has no Disconnect", async () => {
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({
        id: 1,
        name: "Asana",
        status: connected,
        access: makeAccess({ state: "connected", reason: null }),
        used_by_plugins: ["tracker"],
      }),
      makeMemberIntegration({
        id: 2,
        name: "Box",
        status: connected,
        access: makeAccess({
          state: "connected",
          reason: null,
          required: true,
        }),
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
  expect(
    screen.getByRole("menuitem", { name: connectionCopy.disconnect.label })
  ).toHaveAttribute("aria-disabled", "true");
  // Required keeps its own rule: no Disconnect, so no menu.
  const box = within(await findCard("Box"));
  expect(box.getByText("Connected")).toBeVisible();
  expect(box.queryByRole("button")).not.toBeInTheDocument();
});

test.each([
  ["connected", true],
  ["not connected", false],
])(
  "the user's own private %s integration has Delete in its card menu",
  async (_label, isConnected) => {
    mockCreateOnly = true;
    window.history.replaceState(
      null,
      "",
      "/app/customize/integrations?filter=mine"
    );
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
    // A card that is not connected keeps its main action.
    expect(
      card.queryByRole("button", { name: "Connect Reports" }) !== null
    ).toBe(!isConnected);
    expect(card.queryByText("Connected") !== null).toBe(isConnected);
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

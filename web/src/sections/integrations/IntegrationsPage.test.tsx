import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { PointerEventsCheckLevel } from "@testing-library/user-event";
import { toast } from "@opal/layouts";
import IntegrationsPage from "@/sections/integrations/IntegrationsPage";
import CatalogSetupPage from "@/sections/integrations/CatalogSetupPage";
import messages from "@/i18n/messages/en.json";
import {
  makeDetail,
  makeIntegration,
  mockFetch,
  mockProbe,
  optionStarting,
  requestBody,
} from "@tests/setup/integrationTestUtils";
import { makeAccess } from "@tests/setup/memberIntegrationTestUtils";
import type { CatalogIntegrationView } from "@/lib/integrations/types";

const copy = messages.admin.integrations;
const kindCopy = messages.customize.integrations.kind;
const catalogCopy = copy.catalog;
const mockPush = jest.fn();
const mockReplace = jest.fn();
let mockGlobalHolder = true;
let mockScopedManager = false;
let mockPlayground = false;

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  useRouter: () => ({ push: mockPush, replace: mockReplace }),
  usePathname: () => window.location.pathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
  useParams: () => mockParams,
}));
let mockParams: { integrationId?: string } = {};
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({
    isGlobalHolder: mockGlobalHolder,
    isScopedManager: mockScopedManager,
  }),
}));
jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => ({ is_playground: mockPlayground }),
}));
// The playground notice renders as Opal markdown. Under Jest, react-markdown's
// default export loads as a module object, so render the source text as is.
jest.mock("react-markdown", () => ({
  __esModule: true,
  default: ({ children }: { children?: string }) => children ?? null,
}));
jest.mock("@/lib/mcp/svc", () => ({
  streamMCPServerProbe: (...args: unknown[]) => mockProbe(...args),
}));
let mockGroups: { id: number; name: string }[] = [];
jest.mock("@/hooks/useShareableGroups", () => ({
  __esModule: true,
  default: () => ({ data: mockGroups }),
}));
let mockUsers: { id: string; email: string }[] = [];
jest.mock("@/hooks/useShareableUsers", () => ({
  __esModule: true,
  default: () => ({ data: mockUsers }),
}));

const linear = makeIntegration();
const reports = makeIntegration({
  id: 2,
  kind: "api",
  shape: "openapi",
  name: "Reports API",
  description: "Weekly reports",
  auth_mode: "shared",
  auth_method: "api_key",
  state: "off",
  setup_reason: "organization_not_connected",
  access: makeAccess({
    installation_policy: "NOT_AVAILABLE",
    can_manage: true,
  }),
});

const SHARE = messages.chat.modals.share;
/** A menu's open list carries its label too: match only the trigger. */
const TRIGGER = { selector: ":not([role=listbox])" };
/** The scope menu of Access: Only those invited (Restricted) or Anyone in
 * your organization. */
const scopeOf = (name: string) => `Access of ${name}`;
/** The level for everyone, beside the scope while it is not Restricted. */
const levelOf = (name: string) => `Access of ${name} for everyone`;

/** The access for everyone, as Restricted, Available or Required. */
function accessValue(name: string): string {
  if (
    screen.getByLabelText(scopeOf(name), TRIGGER).textContent ===
    SHARE.scope.invitedOnly.label
  )
    return "Restricted";
  return screen.getByLabelText(levelOf(name), TRIGGER).textContent ?? "";
}

/** Sets the access for everyone through the scope and level menus. */
async function setAccess(
  user: ReturnType<typeof setupUser>,
  name: string,
  value: "Restricted" | "Available" | "Required"
): Promise<void> {
  if (value === "Restricted") {
    await user.click(screen.getByRole("button", { name: scopeOf(name) }));
    await user.click(
      screen.getByRole("option", { name: SHARE.scope.invitedOnly.label })
    );
    return;
  }
  if (!screen.queryByRole("button", { name: levelOf(name) })) {
    await user.click(screen.getByRole("button", { name: scopeOf(name) }));
    await user.click(
      screen.getByRole("option", { name: SHARE.scope.organization.label })
    );
  }
  if (accessValue(name) === value) return;
  await user.click(screen.getByRole("button", { name: levelOf(name) }));
  await user.click(
    screen.getByRole("option", { name: new RegExp(`^${value}`) })
  );
}

function mockList(extra: Parameters<typeof mockFetch>[0] = {}) {
  return mockFetch({
    "/api/admin/integrations": [linear, reports],
    "/api/admin/integrations/requested": [],
    "/api/integrations/catalog": [],
    "/api/integrations": [],
    ...extra,
  });
}

beforeEach(() => {
  window.history.replaceState(null, "", "/admin/integrations");
  mockPush.mockClear();
  mockReplace.mockClear();
  mockProbe.mockReset();
  mockGlobalHolder = true;
  mockScopedManager = false;
  mockPlayground = false;
  mockGroups = [];
  mockUsers = [];
});
afterEach(() => jest.restoreAllMocks());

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

const AIRTABLE = {
  name: "airtable",
  url: "https://mcp.airtable.com/mcp",
  transport: "http",
  catalog_key: null,
  plugins: [{ id: "p1", name: "airtable-sync" }],
};

test("one table lists the integrations and the catalog entries that the organization has not set up, with Needs setup alone", async () => {
  mockList({
    "/api/admin/integrations": [
      { ...linear, catalog_key: "linear" },
      { ...linear, id: 3, name: "Linear Support", catalog_key: "linear" },
      reports,
    ],
    "/api/integrations/catalog": [
      NOTION_ENTRY,
      { ...NOTION_ENTRY, key: "jira", name: "Jira", can_set_up: false },
      {
        ...NOTION_ENTRY,
        key: "linear",
        name: "Linear",
        description: "Issues and projects",
      },
    ],
  });
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  render(<IntegrationsPage />);

  const table = await screen.findByRole("table", { name: copy.title });
  expect(screen.getAllByRole("table")).toHaveLength(1);
  expect(within(table).queryByText("Jira")).not.toBeInTheDocument();
  // Two shared integrations from one catalog entry, and no Needs setup row
  // for that entry.
  expect(
    within(table).getByRole("row", { name: "Open Linear Support" })
  ).toBeInTheDocument();
  expect(
    within(table).getAllByRole("row", { name: "Open Linear" })
  ).toHaveLength(1);
  expect(
    within(table).queryByText("Issues and projects")
  ).not.toBeInTheDocument();

  const notion = within(
    within(table).getByRole("row", { name: "Open Notion" })
  );
  expect(notion.getByText(kindCopy.mcp_server)).toBeInTheDocument();
  expect(notion.getByText("Pages and databases")).toBeInTheDocument();
  // Needs setup is the one control of the state: no badge repeats it.
  expect(notion.getAllByText("Needs setup")).toHaveLength(1);
  expect(
    notion.queryByRole("button", { name: "Set up Notion" })
  ).not.toBeInTheDocument();
  expect(
    notion.queryByRole("button", { name: "More actions for Notion" })
  ).not.toBeInTheDocument();
  expect(
    notion.getByRole("checkbox", { name: "Select Notion" })
  ).toHaveAccessibleDescription(copy.selectReason.catalogEntry);

  await user.click(notion.getByRole("button", { name: "Needs setup" }));
  await waitFor(() =>
    expect(window.location.pathname + window.location.search).toBe(
      "/admin/integrations/new?catalog=notion"
    )
  );
});

test("the catalog entries follow the search and the type filter", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  mockList({ "/api/integrations/catalog": [NOTION_ENTRY] });
  render(<IntegrationsPage />);
  expect(await screen.findByText("Pages and databases")).toBeInTheDocument();

  await user.click(screen.getByRole("combobox", { name: copy.filters.label }));
  await user.click(screen.getByRole("option", { name: copy.filters.api }));
  expect(screen.getByText("Reports API")).toBeInTheDocument();
  expect(screen.queryByText("Notion")).not.toBeInTheDocument();

  await user.click(screen.getByRole("combobox", { name: copy.filters.label }));
  await user.click(screen.getByRole("option", { name: copy.filters.all }));
  await user.type(
    screen.getByRole("searchbox", { name: copy.search }),
    "linear"
  );
  expect(screen.getByText("Linear")).toBeInTheDocument();
  expect(screen.queryByText("Notion")).not.toBeInTheDocument();
});

test("with no integrations, the catalog entries fill the table", async () => {
  mockList({
    "/api/admin/integrations": [],
    "/api/integrations/catalog": [NOTION_ENTRY],
  });
  render(<IntegrationsPage />);

  expect(await screen.findByText("Pages and databases")).toBeInTheDocument();
  expect(screen.queryByText(copy.empty.title)).not.toBeInTheDocument();
  expect(screen.queryByText(copy.empty.noResults)).not.toBeInTheDocument();
});

test("a link to a catalog entry opens its setup page", async () => {
  window.history.replaceState(
    null,
    "",
    "/admin/integrations/new?catalog=notion"
  );
  mockList({ "/api/integrations/catalog": [NOTION_ENTRY] });
  render(<IntegrationsPage />);

  expect(
    await screen.findByRole("heading", { level: 1, name: "Set up Notion" })
  ).toBeVisible();
});

test("a scoped manager sees the starting access read-only on a catalog setup, and the server starts it Off", async () => {
  mockGlobalHolder = false;
  mockScopedManager = true;
  window.history.replaceState(
    null,
    "",
    "/admin/integrations/new?catalog=notion"
  );
  const fetchMock = mockList({
    "/api/integrations/catalog": [NOTION_ENTRY],
    "POST /api/admin/integrations": makeDetail({ id: 9 }),
  });
  render(<IntegrationsPage />);

  await screen.findByRole("heading", { level: 1, name: "Set up Notion" });
  // The access for everyone reads as text, with no menu.
  expect(accessValue("Notion")).toBe("Restricted");
  expect(
    screen.queryByRole("button", { name: scopeOf("Notion") })
  ).not.toBeInTheDocument();
  await setupUser().click(
    screen.getByRole("button", { name: new RegExp(`^${catalogCopy.submit}$`) })
  );
  await waitFor(() =>
    expect(
      requestBody(fetchMock, "POST", "/api/admin/integrations")
    ).not.toHaveProperty("state")
  );
});

test("the setup link opens the create form also when an integration from the entry exists", async () => {
  window.history.replaceState(
    null,
    "",
    "/admin/integrations/new?catalog=notion"
  );
  const fetchMock = mockList({
    "/api/admin/integrations": [
      makeIntegration({ id: 7, name: "Notion", catalog_key: "notion" }),
    ],
    "/api/integrations/catalog": [NOTION_ENTRY],
    "POST /api/admin/integrations": makeDetail({ id: 9, setup_reason: null }),
  });
  render(<IntegrationsPage />);

  await screen.findByRole("heading", { level: 1, name: "Set up Notion" });
  await setupUser().click(
    screen.getByRole("button", { name: new RegExp(`^${catalogCopy.submit}$`) })
  );

  await waitFor(() =>
    expect(
      requestBody(fetchMock, "POST", "/api/admin/integrations")
    ).toMatchObject({
      oauth_client: { provider_mode: "discovery", client_id: null },
      config: { catalog_key: "notion" },
    })
  );
  await waitFor(() =>
    expect(`${window.location.pathname}${window.location.search}`).toBe(
      "/admin/integrations/9?tab=actions"
    )
  );
});

test("a user who cannot set up a catalog entry reads why and gets no setup form", async () => {
  window.history.replaceState(
    null,
    "",
    "/admin/integrations/new?catalog=notion"
  );
  mockList({
    "/api/integrations/catalog": [{ ...NOTION_ENTRY, can_set_up: false }],
  });
  render(<IntegrationsPage />);

  expect(await screen.findByText(catalogCopy.cannotSetUp)).toBeVisible();
  expect(screen.queryByText(/failed to load/)).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", {
      name: new RegExp(`^${catalogCopy.submit}$`),
    })
  ).not.toBeInTheDocument();
  expect(window.location.pathname).toBe("/admin/integrations/new");
});

test("a setup opens the new integration on the tab that it needs", async () => {
  window.history.replaceState(
    null,
    "",
    "/admin/integrations/new?catalog=notion"
  );
  mockList({
    "/api/integrations/catalog": [NOTION_ENTRY],
    "POST /api/admin/integrations": makeDetail({ id: 9, setup_reason: null }),
  });
  render(<CatalogSetupPage catalogKey="notion" from="admin" />);
  const submit = await screen.findByRole("button", {
    name: new RegExp(`^${catalogCopy.submit}$`),
  });

  await setupUser().click(submit);

  await waitFor(() =>
    expect(`${window.location.pathname}${window.location.search}`).toBe(
      "/admin/integrations/9?tab=actions"
    )
  );
});

test("a setup finishes as a custom add does: the same toast, then the tab that it needs", async () => {
  window.history.replaceState(
    null,
    "",
    "/admin/integrations/new?catalog=notion"
  );
  const toastSuccess = jest.spyOn(toast, "success");
  mockList({
    "/api/integrations/catalog": [NOTION_ENTRY],
    "POST /api/admin/integrations": makeDetail({
      id: 9,
      name: "Notion",
      setup_reason: "missing_client",
    }),
  });
  render(<CatalogSetupPage catalogKey="notion" from="admin" />);
  await setupUser().click(
    await screen.findByRole("button", {
      name: new RegExp(`^${catalogCopy.submit}$`),
    })
  );

  await waitFor(() =>
    expect(`${window.location.pathname}${window.location.search}`).toBe(
      "/admin/integrations/9?tab=configuration"
    )
  );
  expect(toastSuccess).toHaveBeenCalledWith(
    copy.add.created.replace("{name}", "Notion")
  );
});

test("a setup sends the name that the admin enters, and needs a name", async () => {
  window.history.replaceState(
    null,
    "",
    "/admin/integrations/new?catalog=notion"
  );
  const fetchMock = mockList({
    "/api/integrations/catalog": [NOTION_ENTRY],
    "POST /api/admin/integrations": makeDetail({ id: 9, setup_reason: null }),
  });
  render(<CatalogSetupPage catalogKey="notion" from="admin" />);
  const user = setupUser();
  const name = await screen.findByRole("textbox", {
    name: copy.add.name.title,
  });
  const submit = screen.getByRole("button", {
    name: new RegExp(`^${catalogCopy.submit}$`),
  });
  expect(name).toHaveValue("Notion");

  await user.clear(name);
  await user.click(submit);
  expect(await screen.findByText(copy.add.name.required)).toBeVisible();
  expect(name).toHaveFocus();
  expect(() =>
    requestBody(fetchMock, "POST", "/api/admin/integrations")
  ).toThrow();

  await user.type(name, " Notion Sales ");
  await user.click(submit);
  await waitFor(() =>
    expect(
      requestBody(fetchMock, "POST", "/api/admin/integrations")
    ).toMatchObject({ name: "Notion Sales" })
  );
});

test("a setup offers Required, except for one account that signs in after the setup", async () => {
  window.history.replaceState(
    null,
    "",
    "/admin/integrations/new?catalog=notion"
  );
  mockList({ "/api/integrations/catalog": [NOTION_ENTRY] });
  render(<CatalogSetupPage catalogKey="notion" from="admin" />);
  const user = setupUser();
  await screen.findByRole("button", { name: scopeOf("Notion") });
  await setAccess(user, "Notion", "Required");
  expect(accessValue("Notion")).toBe("Required");

  await user.click(screen.getByRole("tab", { name: "Organization" }));
  expect(accessValue("Notion")).toBe("Available");
  await user.click(screen.getByRole("button", { name: levelOf("Notion") }));
  expect(screen.getByRole("option", { name: /^Required/ })).toHaveAttribute(
    "aria-disabled",
    "true"
  );
});

test("a setup gives the groups and the users of Access with Add, with no Save of its own", async () => {
  window.history.replaceState(
    null,
    "",
    "/admin/integrations/new?catalog=notion"
  );
  mockGroups = [{ id: 3, name: "Sales" }];
  mockUsers = [{ id: "u2", email: "ana@example.com" }];
  const fetchMock = mockList({
    "/api/integrations/catalog": [NOTION_ENTRY],
    "POST /api/admin/integrations": makeDetail({ id: 9, setup_reason: null }),
  });
  render(<CatalogSetupPage catalogKey="notion" from="admin" />);
  const user = setupUser();
  const section = within(
    await screen.findByRole("region", { name: copy.access.title })
  );
  await user.type(section.getByPlaceholderText(copy.access.add), "Sales");
  await user.click(await screen.findByRole("option", { name: /^Sales/ }));
  await setAccess(user, "Notion", "Restricted");
  await user.type(section.getByPlaceholderText(copy.access.add), "ana");
  await user.click(
    await screen.findByRole("option", { name: /ana@example.com/ })
  );
  expect(section.queryByRole("button", { name: /^Save/ })).toBeNull();

  await user.click(
    screen.getByRole("button", {
      name: new RegExp(`^${catalogCopy.submit}$`),
    })
  );
  await waitFor(() =>
    expect(
      requestBody(fetchMock, "POST", "/api/admin/integrations")
    ).toMatchObject({
      state: "off",
      group_settings: [{ group_id: 3, state: "available" }],
      added_user_ids: ["u2"],
    })
  );
});

test("a failed setup shows its error in the Sign-in section, above Access", async () => {
  window.history.replaceState(
    null,
    "",
    "/admin/integrations/new?catalog=notion"
  );
  mockList({
    "/api/integrations/catalog": [NOTION_ENTRY],
    "POST /api/admin/integrations": () => new Response("{}", { status: 500 }),
  });
  render(<CatalogSetupPage catalogKey="notion" from="admin" />);
  await setupUser().click(
    await screen.findByRole("button", {
      name: new RegExp(`^${catalogCopy.submit}$`),
    })
  );
  const error = await screen.findByText(
    catalogCopy.createFailed.replace("{name}", "Notion")
  );
  expect(
    screen
      .getByRole("tab", { name: "Organization" })
      .compareDocumentPosition(error) & Node.DOCUMENT_POSITION_FOLLOWING
  ).toBeTruthy();
  expect(
    error.compareDocumentPosition(
      screen.getByLabelText(scopeOf("Notion"), TRIGGER)
    ) & Node.DOCUMENT_POSITION_FOLLOWING
  ).toBeTruthy();
});

test("a setup starts from the entry's description and sends the one that the admin edits", async () => {
  window.history.replaceState(
    null,
    "",
    "/admin/integrations/new?catalog=notion"
  );
  const fetchMock = mockList({
    "/api/integrations/catalog": [NOTION_ENTRY],
    "POST /api/admin/integrations": makeDetail({ id: 9, setup_reason: null }),
  });
  render(<CatalogSetupPage catalogKey="notion" from="admin" />);
  const user = setupUser();
  const description = await screen.findByRole("textbox", {
    name: copy.add.description.title,
  });
  expect(description).toHaveValue("Pages and databases");

  await user.clear(description);
  await user.type(description, "Sales wiki");
  await user.click(
    screen.getByRole("button", {
      name: new RegExp(`^${catalogCopy.submit}$`),
    })
  );
  await waitFor(() =>
    expect(
      requestBody(fetchMock, "POST", "/api/admin/integrations")
    ).toMatchObject({ description: "Sales wiki" })
  );
});

test("Enter in the name field sends the setup once, also when pressed again while it is sent", async () => {
  window.history.replaceState(
    null,
    "",
    "/admin/integrations/new?catalog=notion"
  );
  const fetchMock = mockList({
    "/api/integrations/catalog": [NOTION_ENTRY],
    "POST /api/admin/integrations": () => new Promise<never>(() => {}),
  });
  render(<CatalogSetupPage catalogKey="notion" from="admin" />);
  const user = setupUser();
  const name = await screen.findByRole("textbox", {
    name: copy.add.name.title,
  });

  await user.type(name, " Sales{Enter}");
  await screen.findByRole("button", { name: catalogCopy.submitting });
  await user.type(name, "{Enter}");

  expect(
    requestBody(fetchMock, "POST", "/api/admin/integrations")
  ).toMatchObject({ name: "Notion Sales" });
  expect(
    fetchMock.mock.calls.filter(
      ([url, init]) =>
        String(url) === "/api/admin/integrations" && init?.method === "POST"
    )
  ).toHaveLength(1);
});

const GOOGLE_ENTRY: CatalogIntegrationView = {
  ...NOTION_ENTRY,
  key: "google_workspace",
  name: "Google Workspace",
  description: "Gmail, Docs and more",
  category: "productivity",
  needs_oauth_client: true,
  setup_steps: [{ text: "Create an OAuth client.", url: null }],
  products: [
    {
      key: "gmail",
      name: "Gmail",
      url: "https://gmailmcp.googleapis.com/mcp/v1",
      default_on: true,
      allowed: true,
      reason: null,
    },
    {
      key: "docs",
      name: "Docs",
      url: "https://docsmcp.googleapis.com/mcp/v1",
      default_on: true,
      allowed: true,
      reason: null,
    },
  ],
};

const CLIENT = messages.admin.integrations.signIn.oauth.providerMode.title;
const CLIENT_ID = messages.admin.integrations.signIn.oauth.clientId;

/** Picks the organization's own OAuth client as the client of a catalog app. */
async function pickOwnClient(user: ReturnType<typeof setupUser>) {
  await user.click(screen.getByRole("combobox", { name: CLIENT }));
  await user.click(optionStarting("Enter client ID and secret"));
}

test.each([
  ["without Onyx's client, asks for the organization's client", false],
  ["with Onyx's client, offers the own OAuth app as a client", true],
])("a catalog entry that needs a client %s", async (_name, onyxClient) => {
  window.history.replaceState(
    null,
    "",
    "/admin/integrations/new?catalog=google_workspace"
  );
  mockList({
    "/api/integrations/catalog": [
      { ...GOOGLE_ENTRY, onyx_client_available: onyxClient },
    ],
  });
  render(<IntegrationsPage />);

  await screen.findByRole("heading", {
    level: 1,
    name: "Set up Google Workspace",
  });
  expect(!!screen.queryByText(catalogCopy.steps.title)).toBe(!onyxClient);
  expect(!!screen.queryByLabelText(CLIENT_ID)).toBe(!onyxClient);
  expect(!!screen.queryByRole("combobox", { name: CLIENT })).toBe(onyxClient);
});

test("a catalog entry that needs no client shows its steps, with the redirect URI inside the step that names it, and asks for no client", async () => {
  window.history.replaceState(
    null,
    "",
    "/admin/integrations/new?catalog=notion"
  );
  mockList({
    "/api/integrations/catalog": [
      {
        ...NOTION_ENTRY,
        setup_steps: [
          {
            text: "Open the clients of the workspace.",
            url: "https://www.notion.com/help/notion-mcp",
          },
          { text: "Approve this redirect URI.", shows: "redirect_uri" },
        ],
      },
    ],
  });
  render(<IntegrationsPage />);

  await screen.findByRole("heading", { level: 1, name: "Set up Notion" });
  expect(
    screen.getByText(catalogCopy.steps.beforeConnectTitle)
  ).toBeInTheDocument();
  const [open, approve] = screen.getAllByRole("listitem");
  expect(
    within(open!).getByRole("link", { name: catalogCopy.steps.open })
  ).toHaveAttribute("href", "https://www.notion.com/help/notion-mcp");
  expect(
    within(open!).queryByLabelText(catalogCopy.steps.redirectUri)
  ).toBeNull();
  expect(
    within(approve!).getByLabelText(catalogCopy.steps.redirectUri)
  ).toHaveValue(NOTION_ENTRY.redirect_uri);
  expect(screen.getAllByLabelText(catalogCopy.steps.redirectUri)).toHaveLength(
    1
  );
  expect(screen.queryByLabelText(CLIENT_ID)).toBeNull();
  expect(screen.queryByText(catalogCopy.steps.title)).toBeNull();
});

test("the organization's own client shows the scopes inside the step that names them, with the copy button inside the field, and copies them comma-separated", async () => {
  window.history.replaceState(
    null,
    "",
    "/admin/integrations/new?catalog=google_workspace"
  );
  mockList({
    "/api/integrations/catalog": [
      {
        ...GOOGLE_ENTRY,
        setup_steps: [
          ...GOOGLE_ENTRY.setup_steps,
          { text: "Add these scopes.", shows: "scopes" },
        ],
      },
    ],
    "/api/integrations/catalog/google_workspace/scopes?products=gmail&products=docs":
      [
        "https://www.googleapis.com/auth/gmail.readonly",
        "https://www.googleapis.com/auth/documents",
      ],
  });
  render(<IntegrationsPage />);
  const user = setupUser();

  const scopes = await screen.findByLabelText<HTMLInputElement>(
    catalogCopy.steps.scopes
  );
  expect(scopes.closest("li")).toHaveTextContent("Add these scopes.");
  expect(scopes).toHaveAttribute("data-font", "mono");
  expect(scopes).toHaveValue(
    "https://www.googleapis.com/auth/gmail.readonly, https://www.googleapis.com/auth/documents"
  );
  const copyScopes = screen.getByRole("button", {
    name: catalogCopy.steps.copyScopes,
  });
  expect(scopes.closest(".opal-input")).toContainElement(copyScopes);
  await user.click(copyScopes);
  await waitFor(async () =>
    expect(await navigator.clipboard.readText()).toBe(
      "https://www.googleapis.com/auth/gmail.readonly,https://www.googleapis.com/auth/documents"
    )
  );
});

test("an entry with no step that names the scopes neither reads nor shows them", async () => {
  window.history.replaceState(
    null,
    "",
    "/admin/integrations/new?catalog=slack"
  );
  const fetchMock = mockList({
    "/api/integrations/catalog": [
      {
        ...GOOGLE_ENTRY,
        key: "slack",
        name: "Slack",
        setup_steps: [
          { text: "Add this redirect URL.", shows: "redirect_uri" },
        ],
      },
    ],
  });
  render(<IntegrationsPage />);

  await screen.findByRole("heading", { level: 1, name: "Set up Slack" });
  expect(screen.getByLabelText(catalogCopy.steps.redirectUri)).toBeVisible();
  expect(screen.queryByLabelText(catalogCopy.steps.scopes)).toBeNull();
  expect(
    fetchMock.mock.calls.some(([url]) => String(url).includes("/scopes"))
  ).toBe(false);
});

const GOOGLE_WITH_DRIVE: CatalogIntegrationView = {
  ...GOOGLE_ENTRY,
  onyx_client_available: true,
  products: [
    ...GOOGLE_ENTRY.products,
    {
      key: "drive",
      name: "Drive",
      url: "https://drivemcp.googleapis.com/mcp/v1",
      default_on: true,
      allowed: false,
      reason: "needs_own_client",
    },
  ],
};

test("the Apps card starts folded with the count, shows why an app is unavailable, and the setup adds only the chosen apps", async () => {
  window.history.replaceState(
    null,
    "",
    "/admin/integrations/new?catalog=google_workspace"
  );
  const fetchMock = mockList({
    "/api/integrations/catalog": [GOOGLE_WITH_DRIVE],
    "POST /api/admin/integrations": makeDetail({ id: 9, setup_reason: null }),
  });
  render(<IntegrationsPage />);
  const user = setupUser();

  const expand = await screen.findByRole("button", { name: /2 apps/ });
  expect(expand).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByRole("checkbox", { name: "Gmail" })).toBeNull();

  await user.click(expand);
  const docs = await screen.findByRole("checkbox", { name: "Docs" });
  expect(screen.getByRole("checkbox", { name: "Gmail" })).toBeChecked();
  expect(docs).toBeChecked();
  const drive = screen.getByRole("checkbox", { name: "Drive" });
  expect(drive).not.toBeChecked();
  expect(drive).toHaveAttribute("aria-disabled", "true");
  expect(screen.getByText("Needs your own OAuth app.")).toBeInTheDocument();

  await user.click(docs);
  expect(docs).not.toBeChecked();
  expect(screen.getByRole("button", { name: /1 app/ })).toBeInTheDocument();
  await user.click(
    screen.getByRole("button", { name: new RegExp(`^${catalogCopy.submit}$`) })
  );

  await waitFor(() =>
    expect(
      requestBody(fetchMock, "POST", "/api/admin/integrations")
    ).toMatchObject({
      config: {
        products: [
          { key: "gmail", enabled: true },
          { key: "docs", enabled: false },
          { key: "drive", enabled: false },
        ],
      },
    })
  );
});

test("a setup shows the details, the Apps, the sign-in and the access in that order, with a missing app error in the Apps card", async () => {
  window.history.replaceState(
    null,
    "",
    "/admin/integrations/new?catalog=google_workspace"
  );
  mockList({ "/api/integrations/catalog": [GOOGLE_WITH_DRIVE] });
  render(<IntegrationsPage />);
  const user = setupUser();

  const name = await screen.findByRole("textbox", {
    name: copy.add.name.title,
  });
  const apps = screen.getByRole("button", { name: /2 apps/ });
  const method = screen.getByRole("tab", { name: "Organization" });
  const access = screen.getByLabelText(scopeOf("Google Workspace"), TRIGGER);
  const follows = (first: Element, second: Element) =>
    first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING;
  expect(follows(name, apps)).toBeTruthy();
  expect(follows(apps, method)).toBeTruthy();
  expect(follows(method, access)).toBeTruthy();

  await user.click(apps);
  for (const app of ["Gmail", "Docs"])
    await user.click(await screen.findByRole("checkbox", { name: app }));
  await user.click(
    screen.getByRole("button", { name: new RegExp(`^${catalogCopy.submit}$`) })
  );
  const error = await screen.findByText(catalogCopy.products.required);
  // The error sits in the Apps card, before the sign-in.
  expect(follows(apps, error)).toBeTruthy();
  expect(follows(error, method)).toBeTruthy();
});

test("a setup with its own client ends with an Advanced section after Access", async () => {
  window.history.replaceState(
    null,
    "",
    "/admin/integrations/new?catalog=google_workspace"
  );
  mockList({ "/api/integrations/catalog": [GOOGLE_WITH_DRIVE] });
  render(<IntegrationsPage />);
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });

  const access = await screen.findByLabelText(
    scopeOf("Google Workspace"),
    TRIGGER
  );
  // Onyx's own client has nothing to set under Advanced.
  expect(
    screen.queryByRole("region", { name: copy.add.advanced })
  ).not.toBeInTheDocument();
  await user.click(
    screen.getByRole("combobox", {
      name: copy.signIn.oauth.providerMode.title,
    })
  );
  await user.click(
    screen.getByRole("option", { name: /^Enter client ID and secret/ })
  );
  const advanced = screen.getByRole("region", { name: copy.add.advanced });
  expect(
    access.compareDocumentPosition(advanced) & Node.DOCUMENT_POSITION_FOLLOWING
  ).toBeTruthy();
  await user.click(
    within(advanced).getByRole("button", {
      name: `Expand ${copy.add.advanced}`,
    })
  );
  expect(
    within(advanced).getByRole("textbox", {
      name: copy.signIn.oauth.clientAuthentication.title,
    })
  ).toHaveValue("From the server");
});

test("an app that the own OAuth app serves becomes selectable, and a setup with no app asks for one", async () => {
  window.history.replaceState(
    null,
    "",
    "/admin/integrations/new?catalog=google_workspace"
  );
  const fetchMock = mockList({
    "/api/integrations/catalog": [GOOGLE_WITH_DRIVE],
    "POST /api/admin/integrations": makeDetail({ id: 9, setup_reason: null }),
  });
  render(<IntegrationsPage />);
  const user = setupUser();

  await user.click(await screen.findByRole("button", { name: /2 apps/ }));
  await pickOwnClient(user);
  await user.type(screen.getByLabelText(CLIENT_ID), "own-id");
  const drive = screen.getByRole("checkbox", { name: "Drive" });
  expect(drive).not.toHaveAttribute("aria-disabled");
  expect(drive).toBeChecked();
  expect(screen.getByRole("button", { name: /3 apps/ })).toBeInTheDocument();

  for (const name of ["Gmail", "Docs", "Drive"])
    await user.click(screen.getByRole("checkbox", { name }));
  const submit = screen.getByRole("button", {
    name: new RegExp(`^${catalogCopy.submit}$`),
  });
  await user.click(submit);
  expect(
    await screen.findByText(catalogCopy.products.required)
  ).toBeInTheDocument();
  expect(() =>
    requestBody(fetchMock, "POST", "/api/admin/integrations")
  ).toThrow();

  await user.click(screen.getByRole("checkbox", { name: "Drive" }));
  await user.click(submit);
  await waitFor(() =>
    expect(
      requestBody(fetchMock, "POST", "/api/admin/integrations")
    ).toMatchObject({
      config: {
        products: [
          { key: "gmail", enabled: false },
          { key: "docs", enabled: false },
          { key: "drive", enabled: true },
        ],
      },
    })
  );
});

test("an entry with one app has no Apps card", async () => {
  window.history.replaceState(
    null,
    "",
    "/admin/integrations/new?catalog=notion"
  );
  mockList({ "/api/integrations/catalog": [NOTION_ENTRY] });
  render(<IntegrationsPage />);

  await screen.findByRole("heading", { level: 1, name: "Set up Notion" });
  expect(
    screen.queryByRole("button", { name: /\d+ apps?/ })
  ).not.toBeInTheDocument();
});

test.each([
  ["Onyx's own client", false, "onyx"],
  ["the own OAuth app", true, "discovery"],
])(
  "a catalog entry with Onyx's client sets up on %s",
  async (_name, ownClient, providerMode) => {
    window.history.replaceState(
      null,
      "",
      "/admin/integrations/new?catalog=google_workspace"
    );
    const [gmail, docs] = GOOGLE_ENTRY.products;
    const fetchMock = mockList({
      "/api/integrations/catalog": [
        {
          ...GOOGLE_ENTRY,
          onyx_client_available: true,
          products: [
            { ...gmail!, default_on: false },
            { ...docs!, allowed: false, reason: "needs_own_client" },
          ],
        },
      ],
      "POST /api/admin/integrations": makeDetail({ id: 9, setup_reason: null }),
    });
    render(<IntegrationsPage />);
    const user = setupUser();

    await screen.findByRole("heading", {
      level: 1,
      name: "Set up Google Workspace",
    });
    if (ownClient) {
      await pickOwnClient(user);
      await user.type(screen.getByLabelText(CLIENT_ID), "own-id");
    }
    await user.click(
      screen.getByRole("button", {
        name: new RegExp(`^${catalogCopy.submit}$`),
      })
    );

    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({
        oauth_client: {
          provider_mode: providerMode,
          client_id: ownClient ? "own-id" : null,
        },
        // Each app that the client can serve is on.
        config: {
          products: [
            { key: "gmail", enabled: true },
            { key: "docs", enabled: ownClient },
          ],
        },
      })
    );
  }
);

test("shows each integration with its type and its access, or what it waits for", async () => {
  mockList();
  render(<IntegrationsPage />);

  const table = await screen.findByRole("table", { name: copy.title });
  for (const column of [copy.columns.name, copy.columns.access])
    expect(
      within(table).getByRole("columnheader", { name: column })
    ).toBeInTheDocument();

  const row = within(within(table).getByRole("row", { name: "Open Linear" }));
  expect(row.getByText(kindCopy.mcp_server)).toBeInTheDocument();
  expect(row.getByText("Manage issues")).toBeInTheDocument();
  expect(
    row.getByRole("button", { name: "Access of Linear" })
  ).toHaveTextContent("Available");
  expect(row.queryByText("Needs setup")).not.toBeInTheDocument();

  // An integration that needs setup says what the setup needs, in place of
  // its description, and has no access select.
  const reportsRow = within(
    within(table).getByRole("row", { name: "Open Reports API" })
  );
  expect(reportsRow.getByText(kindCopy.openapi)).toBeInTheDocument();
  expect(
    reportsRow.getByText("Connect the organization account.")
  ).toBeInTheDocument();
  expect(reportsRow.queryByText("Weekly reports")).not.toBeInTheDocument();
  expect(reportsRow.getAllByText("Needs setup")).toHaveLength(1);
  expect(
    reportsRow.getByRole("button", { name: "Needs setup" })
  ).toBeInTheDocument();
  expect(
    reportsRow.queryByRole("button", { name: "Access of Reports API" })
  ).not.toBeInTheDocument();
});

test("a cut description shows in full in a tooltip", async () => {
  jest.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockReturnValue(100);
  const description = "A long reason that does not fit on one line";
  mockFetch({
    "/api/admin/integrations": [
      { ...reports, setup_reason: null, description },
    ],
  });
  render(<IntegrationsPage />);

  await setupUser().hover(await screen.findByText(description));
  expect(await screen.findByRole("tooltip")).toHaveTextContent(description);
});

test("on a phone the list shows only the name", async () => {
  const width = window.innerWidth;
  window.innerWidth = 390;
  try {
    mockList();
    render(<IntegrationsPage />);

    const table = await screen.findByRole("table");
    await waitFor(() =>
      expect(
        within(table).queryByText(copy.columns.access)
      ).not.toBeInTheDocument()
    );
    expect(within(table).getByText(copy.columns.name)).toBeInTheDocument();
    expect(
      screen.getByRole("combobox", { name: copy.filters.label })
    ).toBeInTheDocument();
  } finally {
    window.innerWidth = width;
  }
});

test("an organization-wide action manager picks Restricted, Available or Required", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  const fetchMock = mockList({
    "PUT /api/admin/integrations/1/availability": makeDetail(),
  });
  render(<IntegrationsPage />);
  await user.click(
    await screen.findByRole("button", { name: "Access of Linear" })
  );
  expect(
    screen.getAllByRole("option").map((option) => option.textContent)
  ).toEqual([
    `Restricted${copy.access.off}`,
    `Available${copy.access.available}`,
    `Required${copy.access.required}`,
  ]);
  await user.click(screen.getByRole("option", { name: /^Required/ }));
  await waitFor(() =>
    expect(
      requestBody(fetchMock, "PUT", "/api/admin/integrations/1/availability")
    ).toEqual({
      state: "required",
      group_settings: [],
      added_user_ids: [],
      removed_user_ids: [],
    })
  );
});

test("an integration that is off shows Restricted and its access select saves only the access, quietly", async () => {
  const toastSuccess = jest.spyOn(toast, "success");
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  const fetchMock = mockList({
    "/api/admin/integrations": [{ ...linear, state: "off" }],
    "PATCH /api/admin/integrations/1": linear,
    "PUT /api/admin/integrations/1/availability": makeDetail(),
  });
  render(<IntegrationsPage />);
  const select = await screen.findByRole("button", {
    name: "Access of Linear",
  });
  expect(select).toHaveTextContent("Restricted");

  await user.click(select);
  await user.click(screen.getByRole("option", { name: /^Available/ }));
  await waitFor(() =>
    expect(
      requestBody(fetchMock, "PUT", "/api/admin/integrations/1/availability")
    ).toEqual({
      state: "available",
      group_settings: [],
      added_user_ids: [],
      removed_user_ids: [],
    })
  );
  expect(
    fetchMock.mock.calls.some(([, init]) => init?.method === "PATCH")
  ).toBe(false);
  await waitFor(() => expect(select).toBeEnabled());
  expect(toastSuccess).not.toHaveBeenCalled();
});

test("a failed access save in the table shows the error", async () => {
  const toastError = jest.spyOn(toast, "error");
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  mockList({
    "PUT /api/admin/integrations/1/availability": () =>
      new Response(JSON.stringify({ detail: "Not saved." }), { status: 500 }),
  });
  render(<IntegrationsPage />);
  await user.click(
    await screen.findByRole("button", { name: "Access of Linear" })
  );
  await user.click(screen.getByRole("option", { name: /^Required/ }));
  await waitFor(() => expect(toastError).toHaveBeenCalledWith("Not saved."));
  expect(
    screen.getByRole("button", { name: "Access of Linear" })
  ).toHaveTextContent("Available");
});

test("a scoped manager sees the access and cannot change it", async () => {
  mockGlobalHolder = false;
  mockScopedManager = true;
  mockList();
  render(<IntegrationsPage />);
  expect(
    await screen.findByRole("button", { name: "Access of Linear" })
  ).toBeDisabled();
});

test("lists an integration that needs setup first", async () => {
  mockList();
  render(<IntegrationsPage />);
  const table = await screen.findByRole("table", { name: copy.title });
  const names = within(table)
    .getAllByRole("row")
    .slice(1)
    .map((row) => row.textContent ?? "");
  expect(names[0]).toContain("Reports API");
  expect(names[1]).toContain("Linear");
});

function rowNames(table: HTMLElement): string[] {
  return within(table)
    .getAllByRole("row")
    .slice(1)
    .map((row) => row.getAttribute("aria-label") ?? "");
}

test.each([
  {
    column: copy.columns.name,
    ascending: ["Open Linear", "Open Notion", "Open Reports API"],
  },
  {
    // By the shown label: Available, Needs setup, Restricted.
    column: copy.columns.access,
    ascending: ["Open Linear", "Open Notion", "Open Reports API"],
  },
])(
  "sorting by $column toggles ascending, descending, then the default order",
  async ({ column, ascending }) => {
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });
    mockList({
      "/api/admin/integrations": [
        linear,
        { ...reports, setup_reason: null, state: "off" },
      ],
      "/api/integrations/catalog": [NOTION_ENTRY],
    });
    render(<IntegrationsPage />);
    const table = await screen.findByRole("table", { name: copy.title });
    await within(table).findByRole("row", { name: "Open Notion" });
    // The integrations by name, then the catalog entries.
    const initial = ["Open Linear", "Open Reports API", "Open Notion"];
    expect(rowNames(table)).toEqual(initial);

    const header = within(table).getByRole("columnheader", { name: column });
    const sort = within(header).getByRole("button", {
      name: messages.opal.table.sortColumn.replace("{title}", column),
    });
    await user.click(sort);
    expect(rowNames(table)).toEqual(ascending);
    expect(header).toHaveAttribute("aria-sort", "ascending");
    await user.click(sort);
    expect(rowNames(table)).toEqual([...ascending].reverse());
    expect(header).toHaveAttribute("aria-sort", "descending");
    await user.click(sort);
    expect(rowNames(table)).toEqual(initial);
    expect(header).toHaveAttribute("aria-sort", "none");
  }
);

test("the name column resizes against the access column", async () => {
  mockList();
  render(<IntegrationsPage />);
  const table = await screen.findByRole("table", { name: copy.title });
  const handle = (name: string) =>
    within(table)
      .getByRole("columnheader", { name })
      .querySelector(".cursor-col-resize");
  expect(handle(copy.columns.name)).toBeInTheDocument();
  // The last data column has only the fixed actions column after it.
  expect(handle(copy.columns.access)).not.toBeInTheDocument();
});

test("the name column keeps 200px in a narrow table", async () => {
  jest.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(320);
  mockList();
  render(<IntegrationsPage />);
  const table = await screen.findByRole("table", { name: copy.title });
  expect(
    within(table).getByRole("columnheader", { name: copy.columns.name })
  ).toHaveStyle({ width: "200px" });
});

test("filters by kind and by search", async () => {
  const user = setupUser();
  mockList();
  render(<IntegrationsPage />);
  await screen.findByText("Linear");

  // The type filter keeps its name after a pick, and its "all" option names
  // types, not sources.
  const filter = screen.getByRole("combobox", { name: copy.filters.label });
  expect(filter).toHaveValue(copy.filters.all);
  await user.click(filter);
  await user.click(screen.getByRole("option", { name: copy.filters.api }));
  expect(
    screen.getByRole("combobox", { name: copy.filters.label })
  ).toHaveValue(copy.filters.api);
  expect(screen.queryByText("Linear")).not.toBeInTheDocument();
  expect(screen.getByText("Reports API")).toBeInTheDocument();

  await user.click(filter);
  await user.click(screen.getByRole("option", { name: copy.filters.mcp }));
  expect(screen.getByText("Linear")).toBeInTheDocument();
  expect(screen.queryByText("Reports API")).not.toBeInTheDocument();

  await user.click(filter);
  // The filter names types only: MCP servers and Apps.
  expect(screen.getAllByRole("option").map((o) => o.textContent)).toEqual([
    copy.filters.all,
    copy.filters.mcp,
    copy.filters.api,
  ]);
  await user.click(screen.getByRole("option", { name: copy.filters.all }));
  await user.type(screen.getByRole("searchbox", { name: copy.search }), "week");
  expect(screen.getByText("Reports API")).toBeInTheDocument();
  expect(screen.queryByText("Linear")).not.toBeInTheDocument();

  await user.clear(screen.getByRole("searchbox", { name: copy.search }));
  await user.type(
    screen.getByRole("searchbox", { name: copy.search }),
    "nothing"
  );
  expect(screen.getByText(copy.empty.noResults)).toBeInTheDocument();
});

test("hides Add without manage:actions", async () => {
  mockGlobalHolder = false;
  mockList();
  render(<IntegrationsPage />);
  await screen.findByText("Linear");
  expect(
    screen.queryByRole("button", { name: copy.add.label })
  ).not.toBeInTheDocument();
});

test("the Add menu has Browse the directory, MCP server and Custom API", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  mockList({ "/api/integrations/catalog": [NOTION_ENTRY] });
  render(<IntegrationsPage />);
  await screen.findByText("Linear");

  await user.click(screen.getByRole("button", { name: copy.add.label }));
  expect(
    (await screen.findAllByRole("menuitem")).map((item) => item.textContent)
  ).toEqual([
    copy.add.menu.browse + copy.add.menu.browseDescription,
    copy.add.menu.mcpServer + copy.add.modal.mcp_server.description,
    copy.add.menu.customApi + copy.add.modal.api.description,
  ]);
  expect(
    screen.getByRole("menuitem", { name: /^Browse the directory/ })
  ).toHaveAttribute("href", "/admin/integrations/new?browse=1");
  expect(
    screen.getByRole("menuitem", { name: new RegExp(copy.add.menu.customApi) })
  ).toHaveAttribute("href", "/admin/integrations/new?kind=api");
});

test("with no app that the admin can set up, the Add menu has no Browse the directory", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  mockList({
    "/api/integrations/catalog": [{ ...NOTION_ENTRY, can_set_up: false }],
  });
  render(<IntegrationsPage />);
  await screen.findByText("Linear");

  await user.click(screen.getByRole("button", { name: copy.add.label }));
  expect(
    (await screen.findAllByRole("menuitem")).map((item) => item.textContent)
  ).toEqual([
    copy.add.menu.mcpServer + copy.add.modal.mcp_server.description,
    copy.add.menu.customApi + copy.add.modal.api.description,
  ]);
});

test("Needs setup opens the configuration of an integration that needs setup", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  mockList();
  render(<IntegrationsPage />);

  const reportsRow = within(
    await screen.findByRole("row", { name: "Open Reports API" })
  );
  await user.click(reportsRow.getByRole("button", { name: "Needs setup" }));
  await waitFor(() =>
    expect(window.location.pathname + window.location.search).toBe(
      "/admin/integrations/2?tab=configuration"
    )
  );
});

test("a refused organization key reads Needs reconnect, not Needs setup", async () => {
  mockList({
    "/api/admin/integrations": [
      {
        ...reports,
        message: "The service refused the sign-in. Connect it again.",
        organization_status: {
          state: "needs_reconnect",
          reason: "The service refused the sign-in. Connect it again.",
          uses_organization_connection: true,
        },
      },
    ],
  });
  render(<IntegrationsPage />);

  const row = within(
    await screen.findByRole("row", { name: "Open Reports API" })
  );
  expect(
    row.getByRole("button", { name: "Needs reconnect" })
  ).toBeInTheDocument();
  expect(
    row.getByText("The service refused the key. Connect it again.")
  ).toBeInTheDocument();
  expect(row.queryByText("Needs setup")).not.toBeInTheDocument();
});

test("an integration that needs setup has only its state for a user who cannot manage it", async () => {
  mockList({
    "/api/admin/integrations": [{ ...reports, can_manage: false }],
  });
  render(<IntegrationsPage />);

  expect(await screen.findByText("Needs setup")).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Needs setup" })
  ).not.toBeInTheDocument();
});

test("a scoped manager sees no Requested servers", async () => {
  mockGlobalHolder = false;
  mockScopedManager = true;
  const fetchMock = mockList({
    "/api/admin/integrations/requested": [AIRTABLE],
  });
  render(<IntegrationsPage />);

  await screen.findByRole("table", { name: copy.title });
  expect(
    screen.queryByRole("button", { name: `${copy.requested.title} (1)` })
  ).not.toBeInTheDocument();
  expect(
    fetchMock.mock.calls.some(([url]) =>
      String(url).endsWith("/api/admin/integrations/requested")
    )
  ).toBe(false);
});

test("lists the servers that organization plugins need", async () => {
  mockList({
    "/api/admin/integrations/requested": [
      {
        ...AIRTABLE,
        plugins: [...AIRTABLE.plugins, { id: "p2", name: "base-reports" }],
      },
    ],
  });
  render(<IntegrationsPage />);
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });

  // The Requested servers replace the table, with the same search bar.
  const requested = await screen.findByRole("button", {
    name: `${copy.requested.title} (1)`,
  });
  expect(requested).toHaveAttribute("aria-pressed", "false");
  await user.click(requested);
  expect(requested).toHaveAttribute("aria-pressed", "true");
  expect(screen.queryByText("Linear")).not.toBeInTheDocument();
  expect(screen.getByRole("searchbox", { name: copy.search })).toBeVisible();
  // The row opens the add form; its menu offers the same.
  const row = within(screen.getByRole("row", { name: "Set up airtable" }));
  expect(row.getByText("https://mcp.airtable.com/mcp")).toBeInTheDocument();
  expect(row.getByText("airtable-sync and 1 more")).toBeInTheDocument();
  expect(
    row.getByRole("button", { name: "More actions for airtable" })
  ).toBeInTheDocument();
});

test("the Requested servers show while the catalog of an empty list still loads", async () => {
  mockList({
    "/api/admin/integrations": [],
    "/api/admin/integrations/requested": [AIRTABLE],
    "/api/integrations/catalog": () => new Promise(() => {}),
  });
  render(<IntegrationsPage />);
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });

  await user.click(
    await screen.findByRole("button", { name: `${copy.requested.title} (1)` })
  );

  expect(
    await screen.findByRole("row", { name: "Set up airtable" })
  ).toBeInTheDocument();
});

test("a requested server opens the setup page of its catalog entry, or else the add form", async () => {
  mockList({
    "/api/admin/integrations/requested": [
      AIRTABLE,
      {
        name: "Notion",
        url: "https://mcp.notion.com/mcp",
        transport: "http",
        catalog_key: "notion",
        plugins: [{ id: "p2", name: "notion-notes" }],
      },
    ],
  });
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  const openRequested = async () => {
    const view = render(<IntegrationsPage />);
    await user.click(
      await screen.findByRole("button", {
        name: `${copy.requested.title} (2)`,
      })
    );
    return view;
  };

  const first = await openRequested();
  await user.click(screen.getByRole("row", { name: "Set up Notion" }));
  expect(`${window.location.pathname}${window.location.search}`).toBe(
    "/admin/integrations/new?catalog=notion"
  );

  // The click left the list, so the second row starts from the list again.
  first.unmount();
  window.history.replaceState(null, "", "/admin/integrations");
  await openRequested();
  await user.click(screen.getByRole("row", { name: "Set up airtable" }));
  expect(window.location.pathname).toBe("/admin/integrations/new");
  expect(new URLSearchParams(window.location.search).get("server_url")).toBe(
    "https://mcp.airtable.com/mcp"
  );
});

test("a long list shows ten rows a page", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  mockList({
    "/api/admin/integrations": Array.from({ length: 12 }, (_, index) =>
      makeIntegration({
        id: index + 1,
        name: `Server ${String(index + 1).padStart(2, "0")}`,
      })
    ),
  });
  render(<IntegrationsPage />);

  expect(await screen.findByText("Server 10")).toBeInTheDocument();
  expect(screen.queryByText("Server 11")).not.toBeInTheDocument();
  expect(screen.getByText("1–10")).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: /^Show all/ })
  ).not.toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Next page" }));
  expect(await screen.findByText("Server 11")).toBeInTheDocument();
  expect(screen.getByText("Server 12")).toBeInTheDocument();
  expect(screen.queryByText("Server 01")).not.toBeInTheDocument();
});

test("each row has a menu with View details and Delete", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  mockList({
    "/api/admin/integrations": [{ ...linear, state: "off" }],
  });
  render(<IntegrationsPage />);

  await user.click(
    await screen.findByRole("button", { name: "More actions for Linear" })
  );
  expect(
    (await screen.findAllByRole("menuitem")).map((item) => item.textContent)
  ).toEqual([messages.skills.adminTable.viewDetails, "Delete"]);
});

test("Select all and Delete removes every selected integration", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  const fetchMock = mockList({
    "/api/integrations/catalog": [NOTION_ENTRY],
    "DELETE /api/admin/integrations/1": null,
    "DELETE /api/admin/integrations/2": null,
  });
  render(<IntegrationsPage />);

  await screen.findByText("Linear");
  expect(
    screen.queryByRole("button", { name: messages.skills.bulk.moreActions })
  ).not.toBeInTheDocument();

  await user.click(screen.getAllByRole("checkbox")[0]!);
  expect(screen.getByText("2 selected")).toBeInTheDocument();
  await user.click(
    screen.getByRole("button", { name: messages.skills.bulk.moreActions })
  );
  await user.click(await screen.findByRole("menuitem", { name: "Delete" }));
  const dialog = within(await screen.findByRole("dialog"));
  expect(dialog.getByText("Delete 2 integrations?")).toBeInTheDocument();
  await user.click(dialog.getByRole("button", { name: "Delete" }));

  await waitFor(() =>
    expect(
      fetchMock.mock.calls
        .filter(([, init]) => init?.method === "DELETE")
        .map(([input]) => String(input))
        .sort()
    ).toEqual(["/api/admin/integrations/1", "/api/admin/integrations/2"])
  );
});

test("says why an integration cannot be selected for Delete", async () => {
  mockFetch({
    "/api/admin/integrations": [
      makeIntegration({ id: 1, name: "Owned", can_delete: true }),
      makeIntegration({
        id: 2,
        name: "Provided",
        can_manage: true,
        can_delete: false,
      }),
      makeIntegration({
        id: 3,
        name: "Shared",
        can_manage: false,
        can_delete: false,
      }),
    ],
    "/api/admin/integrations/requested": [],
    "/api/integrations": [],
  });
  render(<IntegrationsPage />);

  const owned = await screen.findByRole("checkbox", { name: "Select Owned" });
  expect(owned).not.toHaveAttribute("aria-disabled");
  expect(
    screen.getByRole("checkbox", { name: "Select Provided" })
  ).toHaveAccessibleDescription(copy.selectReason.onyxProvided);
  expect(
    screen.getByRole("checkbox", { name: "Select Shared" })
  ).toHaveAccessibleDescription(copy.selectReason.notManaged);
});

const ALPHA = makeIntegration({ id: 1, name: "Alpha", state: "available" });
const BETA = makeIntegration({ id: 2, name: "Beta", state: "available" });
const UNFINISHED = makeIntegration({
  id: 3,
  name: "Unfinished",
  state: "off",
  setup_reason: "organization_not_connected",
});

function mockBulk(
  integrations: ReturnType<typeof makeIntegration>[],
  extra: Parameters<typeof mockFetch>[0] = {}
) {
  return mockFetch({
    "/api/admin/integrations": integrations,
    "/api/admin/integrations/requested": [],
    "/api/integrations": [],
    ...extra,
  });
}

async function openBulkMenu(
  user: ReturnType<typeof setupUser>,
  names: string[]
) {
  for (const name of names)
    await user.click(
      await screen.findByRole("checkbox", { name: `Select ${name}` })
    );
  await user.click(
    screen.getByRole("button", { name: messages.skills.bulk.moreActions })
  );
  return screen.findByRole("menuitem", {
    name: new RegExp(`^${copy.access.title}`),
  });
}

const ACCESS_ONLY = {
  group_settings: [],
  added_user_ids: [],
  removed_user_ids: [],
};

test("Access in the bulk menu shows the shared access and sets it on each selected integration", async () => {
  const toastSuccess = jest.spyOn(toast, "success");
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  const fetchMock = mockBulk([ALPHA, BETA], {
    "PUT /api/admin/integrations/1/availability": makeDetail(),
    "PUT /api/admin/integrations/2/availability": makeDetail(),
  });
  render(<IntegrationsPage />);

  const access = await openBulkMenu(user, ["Alpha", "Beta"]);
  expect(access).toHaveTextContent("Available");
  await user.click(access);
  await user.click(
    await screen.findByRole("menuitem", { name: /^Restricted/ })
  );

  await waitFor(() =>
    expect(toastSuccess).toHaveBeenCalledWith(
      "Changed the access of 2 integrations"
    )
  );
  for (const id of [1, 2])
    expect(
      requestBody(
        fetchMock,
        "PUT",
        `/api/admin/integrations/${id}/availability`
      )
    ).toEqual({ state: "off", ...ACCESS_ONLY });
});

test("a bulk Access change writes each selected row, including a row that shows that access, and keeps the failed rows selected", async () => {
  const toastSuccess = jest.spyOn(toast, "success");
  const toastError = jest.spyOn(toast, "error");
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  const gamma = makeIntegration({ id: 4, name: "Gamma", state: "required" });
  const fetchMock = mockBulk([ALPHA, { ...BETA, state: "off" }, gamma], {
    "PUT /api/admin/integrations/1/availability": makeDetail(),
    "PUT /api/admin/integrations/2/availability": () =>
      new Response(JSON.stringify({ detail: "Not saved." }), { status: 500 }),
    "PUT /api/admin/integrations/4/availability": makeDetail(),
  });
  render(<IntegrationsPage />);

  // The access differs, so the item shows none.
  const access = await openBulkMenu(user, ["Alpha", "Beta", "Gamma"]);
  expect(access).not.toHaveTextContent(/Available|Restricted|Required/);
  await user.click(access);
  await user.click(await screen.findByRole("menuitem", { name: /^Required/ }));

  await waitFor(() =>
    expect(toastError).toHaveBeenCalledWith(
      "Could not change the access of 1 integration"
    )
  );
  expect(toastSuccess).toHaveBeenCalledWith(
    "Changed the access of 2 integrations"
  );
  // The list can be out of date, so the change also writes a row that shows Required.
  expect(
    requestBody(fetchMock, "PUT", "/api/admin/integrations/4/availability")
  ).toEqual({ state: "required", ...ACCESS_ONLY });
  expect(screen.getByRole("checkbox", { name: "Select Beta" })).toBeChecked();
  for (const name of ["Alpha", "Gamma"])
    expect(
      screen.getByRole("checkbox", { name: `Select ${name}` })
    ).not.toBeChecked();
});

test("a selection with an integration that needs setup has Access off, and Delete on", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  mockBulk([ALPHA, UNFINISHED]);
  render(<IntegrationsPage />);

  const access = await openBulkMenu(user, ["Alpha", "Unfinished"]);
  expect(access).toHaveAttribute("aria-disabled", "true");
  expect(access).toHaveTextContent(copy.access.needsSetup);
  expect(
    screen.getByRole("menuitem", { name: copy.detail.overview.delete.label })
  ).not.toHaveAttribute("aria-disabled", "true");
});

test("a scoped manager gets no Access in the bulk menu", async () => {
  mockGlobalHolder = false;
  mockScopedManager = true;
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  mockBulk([ALPHA]);
  render(<IntegrationsPage />);

  await user.click(
    await screen.findByRole("checkbox", { name: "Select Alpha" })
  );
  await user.click(
    screen.getByRole("button", { name: messages.skills.bulk.moreActions })
  );
  expect(
    await screen.findByRole("menuitem", {
      name: copy.detail.overview.delete.label,
    })
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("menuitem", {
      name: new RegExp(`^${copy.access.title}`),
    })
  ).not.toBeInTheDocument();
});

test("a server that a deleted integration served goes back to Requested", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  let deleted = false;
  mockList({
    "DELETE /api/admin/integrations/1": () => {
      deleted = true;
      return null;
    },
    "DELETE /api/admin/integrations/2": null,
    "/api/admin/integrations/requested": () => (deleted ? [AIRTABLE] : []),
  });
  render(<IntegrationsPage />);

  await screen.findByText("Linear");
  await user.click(screen.getAllByRole("checkbox")[0]!);
  await user.click(
    screen.getByRole("button", { name: messages.skills.bulk.moreActions })
  );
  await user.click(
    await screen.findByRole("menuitem", {
      name: copy.detail.overview.delete.label,
    })
  );
  await user.click(
    await screen.findByRole("button", {
      name: copy.detail.overview.delete.confirm,
    })
  );

  expect(
    await screen.findByRole("button", {
      name: `${copy.requested.title} (1)`,
    })
  ).toBeVisible();
});

test("a search with no requested match keeps the Requested button", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  mockList({
    "/api/admin/integrations/requested": [AIRTABLE],
  });
  render(<IntegrationsPage />);

  await user.type(
    await screen.findByRole("searchbox", { name: copy.search }),
    "linear"
  );

  expect(
    screen.getByRole("button", { name: `${copy.requested.title} (1)` })
  ).toBeVisible();
});

test("a failed list of requested servers says so", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  mockList({
    "/api/admin/integrations/requested": () =>
      new Response(JSON.stringify({ detail: "boom" }), { status: 500 }),
  });
  render(<IntegrationsPage />);

  // The button stays, so the failure is not mistaken for no requests.
  await user.click(
    await screen.findByRole("button", { name: copy.requested.title })
  );
  expect(
    await screen.findByText(copy.requested.loadFailed)
  ).toBeInTheDocument();
});

test("a failed catalog keeps the integrations and offers Retry", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  let catalogFails = true;
  const fetchMock = mockList({
    "/api/integrations/catalog": () =>
      catalogFails
        ? new Response(JSON.stringify({ detail: "boom" }), { status: 500 })
        : [NOTION_ENTRY],
  });
  render(<IntegrationsPage />);

  expect(await screen.findByText(catalogCopy.loadFailed)).toBeInTheDocument();
  const table = screen.getByRole("table", { name: copy.title });
  expect(within(table).getByText("Linear")).toBeInTheDocument();
  expect(within(table).getByText("Reports API")).toBeInTheDocument();

  catalogFails = false;
  const catalogCalls = () =>
    fetchMock.mock.calls.filter(
      ([input]) => String(input) === "/api/integrations/catalog"
    ).length;
  const before = catalogCalls();
  await user.click(screen.getByRole("button", { name: catalogCopy.retry }));

  expect(await screen.findByText("Pages and databases")).toBeInTheDocument();
  expect(catalogCalls()).toBeGreaterThan(before);
  expect(screen.queryByText(catalogCopy.loadFailed)).not.toBeInTheDocument();
});

test("with no integrations, a failed catalog still shows its error and Retry", async () => {
  mockList({
    "/api/admin/integrations": [],
    "/api/integrations/catalog": () =>
      new Response(JSON.stringify({ detail: "boom" }), { status: 500 }),
  });
  render(<IntegrationsPage />);

  expect(await screen.findByText(catalogCopy.loadFailed)).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: catalogCopy.retry })
  ).toBeInTheDocument();
});

test("with no integrations, the empty state waits for the catalog", async () => {
  let releaseCatalog: (value: unknown) => void = () => {};
  mockList({
    "/api/admin/integrations": [],
    "/api/integrations/catalog": () =>
      new Promise((resolve) => {
        releaseCatalog = resolve;
      }),
  });
  render(<IntegrationsPage />);

  await waitFor(() =>
    expect(
      (global.fetch as jest.Mock).mock.calls.some(
        ([input]) => String(input) === "/api/integrations/catalog"
      )
    ).toBe(true)
  );
  expect(screen.queryByText(copy.empty.title)).not.toBeInTheDocument();

  releaseCatalog([NOTION_ENTRY]);
  expect(await screen.findByText("Pages and databases")).toBeInTheDocument();
  expect(screen.queryByText(copy.empty.title)).not.toBeInTheDocument();
});

test("a search or filter keeps only the selected rows that stay visible", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  mockList();
  render(<IntegrationsPage />);

  await screen.findByText("Linear");
  await user.click(screen.getAllByRole("checkbox")[0]!);
  expect(screen.getByText("2 selected")).toBeInTheDocument();
  const search = screen.getByRole("searchbox", { name: copy.search });
  await user.type(search, "Linear");
  expect(screen.getByText("1 selected")).toBeInTheDocument();
  // A row that was hidden does not come back selected.
  await user.clear(search);
  expect(screen.getByText("1 selected")).toBeInTheDocument();
});

test("with no integrations, the empty state replaces the table and offers Add", async () => {
  mockList({ "/api/admin/integrations": [] });
  render(<IntegrationsPage />);

  expect(await screen.findByText(copy.empty.title)).toBeInTheDocument();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  expect(
    screen.getByRole("link", { name: copy.add.menu.mcpServer })
  ).toHaveAttribute("href", "/admin/integrations/new");
  // An empty catalog has no app to browse.
  expect(
    screen.queryByRole("link", { name: copy.add.menu.browse })
  ).not.toBeInTheDocument();
});

// ── Playground caps ──────────────────────────────────────────────────────────

const capsCopy = messages.common.playground.caps;

/** A message with its ICU arguments filled in. */
function filled(message: string, values: Record<string, number>): string {
  return Object.entries(values).reduce(
    (text, [key, value]) => text.replaceAll(`{${key}}`, String(value)),
    message
  );
}

function escaped(text: string): RegExp {
  return new RegExp(text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
}

function mockAtMcpCap() {
  mockPlayground = true;
  return mockList({
    "/api/manage/admin/playground-caps": {
      mcp_servers: { used: 5, limit: 5 },
      custom_apis: { used: 1, limit: 5 },
    },
  });
}

test("on the playground, shows the caps and disables an add option at its cap", async () => {
  mockAtMcpCap();
  render(<IntegrationsPage />);

  expect(
    await screen.findByText(
      escaped(filled(capsCopy.mcpServers, { used: 5, limit: 5 }))
    )
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      escaped(filled(capsCopy.customApis, { used: 1, limit: 5 }))
    )
  ).toBeInTheDocument();
  expect(
    screen.getByText(escaped(capsCopy.integrationsFooter))
  ).toBeInTheDocument();

  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  await user.click(screen.getByRole("button", { name: copy.add.label }));
  const mcp = await screen.findByRole("menuitem", {
    name: new RegExp(copy.add.menu.mcpServer),
  });
  expect(mcp).toHaveAttribute("aria-disabled", "true");
  expect(
    screen.getByRole("menuitem", { name: new RegExp(copy.add.menu.customApi) })
  ).not.toHaveAttribute("aria-disabled", "true");

  await user.hover(mcp);
  expect(
    (await screen.findAllByText(escaped(capsCopy.mcpServersTooltip)))[0]
  ).toBeInTheDocument();
});

test("at the MCP cap, a link that opens the MCP form shows the cap instead", async () => {
  window.history.replaceState(
    null,
    "",
    "/admin/integrations/new?name=Linear&server_url=https%3A%2F%2Fmcp.example.com%2Fmcp"
  );
  mockAtMcpCap();
  render(<IntegrationsPage />);

  expect(
    await screen.findByText(escaped(capsCopy.mcpServersTooltip))
  ).toBeInTheDocument();
  expect(mockProbe).not.toHaveBeenCalled();
});

test("off the playground, neither caps nor a notice", async () => {
  const fetchMock = mockList();
  render(<IntegrationsPage />);

  await screen.findByRole("table");
  expect(screen.queryByText(/MCP servers:/)).not.toBeInTheDocument();
  expect(
    fetchMock.mock.calls.some(([input]) =>
      String(input).includes("playground-caps")
    )
  ).toBe(false);
});

test("Browse the directory lists the catalog by category and search, and Set up opens an app", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  window.history.replaceState(null, "", "/admin/integrations/new?browse=1");
  mockList({
    "/api/admin/integrations": [{ ...linear, catalog_key: "notion" }],
    "/api/integrations/catalog": [
      NOTION_ENTRY,
      { ...NOTION_ENTRY, key: "gh", name: "GitHub", category: "development" },
    ],
  });
  render(<IntegrationsPage />);

  expect(await screen.findByText("GitHub")).toBeInTheDocument();
  expect(await screen.findByText(copy.catalog.added)).toBeInTheDocument();
  const productivity = screen.getByRole("button", { name: "Productivity" });
  await user.click(productivity);
  expect(productivity).toHaveAttribute("aria-pressed", "true");
  expect(screen.queryByText("GitHub")).not.toBeInTheDocument();
  // Set up is a link, so it can open in a new tab.
  const setUp = screen.getByRole("link", { name: "Set up Notion" });
  expect(setUp).toHaveAttribute(
    "href",
    expect.stringContaining("catalog=notion")
  );
  await user.click(setUp);
  await waitFor(() => expect(window.location.search).toBe("?catalog=notion"));
});

test("a private integration from a catalog entry keeps the entry's Needs setup row", async () => {
  mockList({
    "/api/admin/integrations": [
      { ...linear, name: "Notion", catalog_key: "notion", state: "off" },
    ],
    "/api/integrations/catalog": [NOTION_ENTRY],
  });
  render(<IntegrationsPage />);

  const table = await screen.findByRole("table", { name: copy.title });
  const rows = within(table).getAllByRole("row", { name: "Open Notion" });
  expect(rows).toHaveLength(2);
  expect(within(table).getByText("Pages and databases")).toBeInTheDocument();
});

test("an admin integration URL whose id is malformed says it is not available", async () => {
  mockParams = { integrationId: "nope" };
  window.history.replaceState(null, "", "/admin/integrations/nope");
  mockFetch({ "/api/admin/integrations": [] });
  render(<IntegrationsPage />);
  expect(
    await screen.findByText(
      "This integration is not available to you, or it was removed."
    )
  ).toBeVisible();
  mockParams = {};
});

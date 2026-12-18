import { PointerEventsCheckLevel } from "@testing-library/user-event";
import {
  act,
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { headerActionNames, headerActions } from "@tests/setup/detailHeader";
import IntegrationAccessSection from "@/sections/integrations/IntegrationAccessSection";
import IntegrationDetailPage from "@/sections/integrations/IntegrationDetailPage";
import { integrationSectionHref } from "@/lib/integrations/utils";
import messages from "@/i18n/messages/en.json";
import { toast } from "@opal/layouts";
import {
  makeAction,
  makeDetail,
  mockFetch,
  mockProbe,
  optionStarting,
  requestBody,
} from "@tests/setup/integrationTestUtils";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import type {
  AdminIntegrationDetail,
  GraphQLConfig,
  IntegrationConfigView,
  CatalogIntegrationView,
  OpenApiConfigView,
} from "@/lib/integrations/types";

const copy = messages.admin.integrations;
const detailCopy = copy.detail;
// jsdom has no layout, so it has no scrollIntoView.
Element.prototype.scrollIntoView = jest.fn();

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => window.location.pathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
}));

jest.mock("@/lib/mcp/svc", () => ({
  ...jest.requireActual<typeof import("@/lib/mcp/svc")>("@/lib/mcp/svc"),
  streamMCPServerProbe: (...args: unknown[]) => mockProbe(...args),
}));
const PUBLIC_PROBE = {
  kind: "public",
  transport: "STREAMABLE_HTTP",
  tool_count: 2,
  server_name: "Linear",
};

let mockGroups: { id: number; name: string }[] = [];
jest.mock("@/hooks/useShareableGroups", () => ({
  __esModule: true,
  default: () => ({ data: mockGroups }),
}));

let mockGlobalHolder = false;
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({
    isGlobalHolder: mockGlobalHolder,
    isScopedManager: false,
  }),
}));

const URL_DETAIL = "/api/admin/integrations/1";
const URL_ACTIONS = `${URL_DETAIL}/actions`;
const NO_ACTIONS = { default_policy: null, actions: [] };
const OPENAPI_VIEW: OpenApiConfigView = {
  shape: "openapi",
  openapi_document: '{"openapi": "3.0.0"}',
  base_url: "https://reports.example.com",
  endpoints: ["GET /reports List reports"],
  skipped: [],
  operation_keys: ["GET /reports"],
};
/** A new version of the saved spec, so a Save has a change to send. */
const NEW_SPEC: OpenApiConfigView = {
  ...OPENAPI_VIEW,
  openapi_document: '{"openapi": "3.1.0"}',
};

function user() {
  return setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
}

function open(tab?: string) {
  window.history.replaceState(
    null,
    "",
    tab ? `/admin/integrations/1?tab=${tab}` : "/admin/integrations/1"
  );
  render(<IntegrationDetailPage integrationId={1} />);
}

function activePanel(): HTMLElement {
  const panel = document.querySelector<HTMLElement>(
    '[role="tabpanel"][data-state="active"]'
  );
  if (!panel) throw new Error("No active tab panel");
  return panel;
}

/** The Overview panel, which stays mounted while another tab shows. */
function overviewPanel(): HTMLElement {
  const panel = document.querySelector<HTMLElement>(
    '[role="tabpanel"][id$="-content-overview"]'
  );
  if (!panel) throw new Error("No Overview panel");
  return panel;
}

/** The tabs stay mounted, so query only the open one. */
async function inPanel() {
  await waitFor(() => activePanel());
  return within(activePanel());
}

/** Opens the Advanced fold of Configuration. */
async function openAdvanced(
  u: ReturnType<typeof user>,
  view: ReturnType<typeof within>
) {
  await u.click(await view.findByRole("button", { name: "Expand Advanced" }));
}

/** A sign-in change of an individual sign-in asks first; this confirms. */
async function confirmSignInChange(u: ReturnType<typeof user>) {
  const confirm = screen.queryByRole("button", {
    name: detailCopy.configuration.signIn.confirm.submit,
  });
  if (confirm) await u.click(confirm);
}

const METHOD = copy.signIn.method.title;
const CLIENT = copy.signIn.oauth.providerMode.title;
const ONYX_CLIENT = "Onyx's client";
const OWN_CLIENT = "Enter client ID and secret";

/** Picks the sign-in method, then whose account Onyx uses when asked. */
async function chooseSignIn(
  u: ReturnType<typeof user>,
  view: ReturnType<typeof within>,
  method: string,
  account?: string
) {
  const field = view.getByRole("combobox", { name: METHOD });
  if ((field as HTMLInputElement).value !== method) {
    await u.click(field);
    await u.click(optionStarting(method));
  }
  if (account) await u.click(view.getByRole("tab", { name: account }));
}

/** Switches a catalog app between Onyx's client and the organization's
 * own app. */
async function toggleOwnClient(
  u: ReturnType<typeof user>,
  view: ReturnType<typeof within>
) {
  const field = view.getByRole("combobox", { name: CLIENT });
  const next =
    (field as HTMLInputElement).value === OWN_CLIENT ? ONYX_CLIENT : OWN_CLIENT;
  await u.click(field);
  await u.click(optionStarting(next));
}

beforeEach(() => {
  mockGlobalHolder = false;
  mockGroups = [];
  mockProbe.mockReset();
});
afterEach(() => jest.restoreAllMocks());

test("shows the three tabs and opens a tab in the URL", async () => {
  mockFetch({ [URL_DETAIL]: makeDetail() });
  const u = user();
  open();
  expect(
    await screen.findByRole("tab", { name: detailCopy.tabs.overview })
  ).toHaveAttribute("aria-selected", "true");
  expect(
    screen.getByRole("tab", { name: detailCopy.tabs.configuration })
  ).toBeInTheDocument();
  await u.click(screen.getByRole("tab", { name: detailCopy.tabs.actions }));
  expect(window.location.search).toBe("?tab=actions");
});

test("says when the integration does not exist, as every Customize page does", async () => {
  mockFetch({
    [URL_DETAIL]: new Response(JSON.stringify({ detail: "missing" }), {
      status: 404,
    }),
  });
  open();
  expect(
    await screen.findByText(
      "This integration is not available to you, or it was removed."
    )
  ).toBeInTheDocument();
  expect(screen.getByText("Not available")).toBeInTheDocument();
});

test("shows the overview with no on/off switch", async () => {
  mockFetch({ [URL_DETAIL]: makeDetail({ can_manage: false }) });
  open();
  const view = await inPanel();
  expect(await view.findByText("Manage issues")).toBeInTheDocument();
  expect(view.getByText("OAuth · each user signs in")).toBeInTheDocument();
  // A long email is cut on one line, not broken inside a word.
  expect(view.getByText("admin@example.com")).toHaveClass("truncate");
  // A user who cannot change the access reads it as a fact.
  expect(view.getByText(copy.access.title)).toBeInTheDocument();
  expect(view.getByText("Available")).toBeInTheDocument();
  expect(view.queryByRole("combobox", { name: "Access of Linear" })).toBeNull();
  expect(screen.queryByRole("switch", { name: "Enabled" })).toBeNull();
});

// Only the users the caller can give the integration to.
const USERS =
  "/api/users?include_api_keys=false&manageable_for=manage%3Aactions";

test("Configuration holds who gets the integration, and Save stores it in one request", async () => {
  mockGlobalHolder = true;
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({
      group_settings: [{ group_id: 3, group_name: "Sales", state: "required" }],
      user_grants: [{ user_id: "u1", email: "bo@example.com" }],
    }),
    [`PUT ${URL_DETAIL}/availability`]: makeDetail(),
    [USERS]: [
      { id: "u1", email: "bo@example.com" },
      { id: "u2", email: "ana@example.com" },
    ],
    "/api/admin/integrations": [],
    "/api/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();

  await u.click(
    await view.findByRole("combobox", { name: "Access of Linear" })
  );
  expect(
    (await screen.findAllByRole("option")).map((option) => option.textContent)
  ).toEqual([
    `Restricted${copy.access.off}`,
    `Available${copy.access.available}`,
    `Required${copy.access.required}`,
  ]);
  await u.click(screen.getByRole("option", { name: /^Required/ }));
  await u.click(view.getByRole("button", { name: /^Remove Sales/ }));
  await u.click(view.getByRole("button", { name: "Remove bo@example.com" }));
  await u.type(view.getByPlaceholderText(copy.access.users.add), "ana");
  await u.click(await screen.findByRole("option", { name: /ana@example.com/ }));
  // Nothing saves before Save.
  expect(fetchMock.mock.calls.some(([, init]) => init?.method === "PUT")).toBe(
    false
  );
  await u.click(view.getByRole("button", { name: "Save the access" }));

  await waitFor(() =>
    expect(requestBody(fetchMock, "PUT", `${URL_DETAIL}/availability`)).toEqual(
      {
        state: "required",
        group_settings: [{ group_id: 3, state: null }],
        added_user_ids: ["u2"],
        removed_user_ids: ["u1"],
      }
    )
  );
  expect(
    fetchMock.mock.calls.filter(([, init]) => init?.method === "PUT")
  ).toHaveLength(1);
  // The Configuration tab holds the access.
  expect(
    screen.queryByRole("button", { name: "Share" })
  ).not.toBeInTheDocument();
});

test("a link to the Access section, as Move to organization opens, shows Configuration and scrolls to and focuses Access", async () => {
  mockGlobalHolder = true;
  mockFetch({
    [URL_DETAIL]: makeDetail(),
    [USERS]: [],
    "/api/admin/integrations": [],
    "/api/integrations": [],
  });
  const scrolled = jest.mocked(Element.prototype.scrollIntoView);
  scrolled.mockClear();
  window.history.replaceState(null, "", integrationSectionHref(1, "access"));
  render(<IntegrationDetailPage integrationId={1} />);

  const access = await screen.findByRole("region", {
    name: copy.access.title,
  });
  await waitFor(() => expect(access).toHaveFocus());
  expect(scrolled.mock.contexts.some((element) => element === access)).toBe(
    true
  );
  expect(
    within(activePanel()).getByRole("region", { name: copy.access.title })
  ).toBe(access);
});

test("the Access footer shows only with a change, and Cancel restores the saved access and hides it, with no request", async () => {
  mockGlobalHolder = true;
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail(),
    [USERS]: [],
    "/api/admin/integrations": [],
    "/api/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const access = await view.findByRole("region", { name: copy.access.title });
  const policy = within(access).getByRole("combobox", {
    name: "Access of Linear",
  });
  const saved = (policy as HTMLInputElement).value;
  const footerButtons = () =>
    [copy.add.cancel, "Save the access"].map((name) =>
      within(access).queryByRole("button", { name })
    );
  // A clean card has no footer and ends after its fields.
  expect(footerButtons()).toEqual([null, null]);

  await u.click(policy);
  await u.click(screen.getByRole("option", { name: /^Required/ }));
  expect(policy).toHaveValue("Required");
  expect(
    within(access).getByRole("button", { name: "Save the access" })
  ).toBeEnabled();
  await u.click(within(access).getByRole("button", { name: copy.add.cancel }));

  expect(policy).toHaveValue(saved);
  expect(footerButtons()).toEqual([null, null]);
  expect(fetchMock.mock.calls.some(([, init]) => init?.method === "PUT")).toBe(
    false
  );
});

test("a scoped manager changes only the groups and users in scope, and reads the access for everyone", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({
      state: "off",
      access_scope: { can_set_company_access: false, group_ids: [3] },
    }),
    [`PUT ${URL_DETAIL}/availability`]: makeDetail(),
    [USERS]: [],
    "/api/admin/integrations": [],
    "/api/integrations": [],
  });
  mockGroups = [
    { id: 3, name: "Sales" },
    { id: 4, name: "Ops" },
  ];
  const u = user();
  open("configuration");
  const view = await inPanel();

  await u.click(await view.findByPlaceholderText(copy.access.groups.add));
  expect(
    (await screen.findAllByRole("option")).map((option) => option.textContent)
  ).toEqual([
    `Sales${messages.chat.modals.share.addPeople.groupSuggestion.description}`,
  ]);
  expect(
    view.getByRole("combobox", { name: "Access of Linear" })
  ).toBeDisabled();
  await u.click(screen.getByRole("option", { name: /^Sales/ }));
  await u.click(view.getByRole("button", { name: /^Sales · / }));
  await u.click(screen.getByRole("option", { name: /^Available/ }));
  await u.click(view.getByRole("button", { name: "Save the access" }));

  await waitFor(() =>
    expect(requestBody(fetchMock, "PUT", `${URL_DETAIL}/availability`)).toEqual(
      {
        state: null,
        group_settings: [{ group_id: 3, state: "available" }],
        added_user_ids: [],
        removed_user_ids: [],
      }
    )
  );
});

test("a scoped manager reads the groups and users out of scope and cannot change them", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({
      access_scope: { can_set_company_access: false, group_ids: [3] },
      group_settings: [
        { group_id: 3, group_name: "Sales", state: "required" },
        { group_id: 4, group_name: "Ops", state: "off" },
      ],
      user_grants: [
        { user_id: "u1", email: "bo@example.com" },
        { user_id: "u2", email: "al@example.com" },
      ],
    }),
    [`PUT ${URL_DETAIL}/availability`]: makeDetail(),
    [USERS]: [{ id: "u1", email: "bo@example.com" }],
    "/api/admin/integrations": [],
    "/api/integrations": [],
  });
  mockGroups = [
    { id: 3, name: "Sales" },
    { id: 4, name: "Ops" },
  ];
  const u = user();
  open("configuration");
  const view = await inPanel();

  await waitFor(() =>
    expect(
      view.getByRole("button", { name: "Remove bo@example.com" })
    ).toBeInTheDocument()
  );
  expect(
    view.queryByRole("button", { name: "Remove al@example.com" })
  ).not.toBeInTheDocument();
  expect(view.getByText("al@example.com")).toBeInTheDocument();
  // An out-of-scope group is a static pill: no menu and no remove.
  expect(
    view.getByText("Ops · Restricted").closest(".opal-tag")
  ).not.toBeNull();
  expect(
    view.queryByRole("button", { name: /^Ops · / })
  ).not.toBeInTheDocument();
  expect(
    view.queryByRole("button", { name: /^Remove Ops/ })
  ).not.toBeInTheDocument();
  expect(view.getByRole("button", { name: /^Remove Sales/ })).toBeEnabled();

  await u.click(view.getByRole("button", { name: "Remove bo@example.com" }));
  await u.click(view.getByRole("button", { name: /^Sales · / }));
  await u.click(screen.getByRole("option", { name: /^Available/ }));
  await u.click(view.getByRole("button", { name: "Save the access" }));

  await waitFor(() =>
    expect(requestBody(fetchMock, "PUT", `${URL_DETAIL}/availability`)).toEqual(
      {
        state: null,
        group_settings: [{ group_id: 3, state: "available" }],
        added_user_ids: [],
        removed_user_ids: ["u1"],
      }
    )
  );
});

test("a group-only Save keeps the access for everyone that another admin changed", async () => {
  mockGlobalHolder = true;
  mockGroups = [{ id: 3, name: "Sales" }];
  const fetchMock = mockFetch({
    [`PUT ${URL_DETAIL}/availability`]: makeDetail(),
    [USERS]: [],
    "/api/admin/integrations": [],
    "/api/integrations": [],
  });
  const u = user();
  const { rerender } = render(
    <IntegrationAccessSection
      integration={makeDetail({ state: "available" })}
    />
  );
  // A refetch brings the change of another admin.
  rerender(
    <IntegrationAccessSection integration={makeDetail({ state: "off" })} />
  );
  expect(
    screen.getByRole("combobox", { name: "Access of Linear" })
  ).toHaveValue("Restricted");

  await u.click(screen.getByPlaceholderText(copy.access.groups.add));
  await u.click(await screen.findByRole("option", { name: /^Sales/ }));
  await u.click(screen.getByRole("button", { name: /^Sales · / }));
  await u.click(screen.getByRole("option", { name: /^Available/ }));
  await u.click(screen.getByRole("button", { name: "Save the access" }));

  await waitFor(() =>
    expect(requestBody(fetchMock, "PUT", `${URL_DETAIL}/availability`)).toEqual(
      {
        state: null,
        group_settings: [{ group_id: 3, state: "available" }],
        added_user_ids: [],
        removed_user_ids: [],
      }
    )
  );
});

test("a group added under Access is Available, so Save works at once", async () => {
  mockGlobalHolder = true;
  mockGroups = [{ id: 3, name: "Sales" }];
  const fetchMock = mockFetch({
    [`PUT ${URL_DETAIL}/availability`]: makeDetail(),
    [USERS]: [],
    "/api/admin/integrations": [],
    "/api/integrations": [],
  });
  const u = user();
  render(
    <IntegrationAccessSection integration={makeDetail({ state: "off" })} />
  );

  await u.click(screen.getByPlaceholderText(copy.access.groups.add));
  await u.click(await screen.findByRole("option", { name: /^Sales/ }));
  expect(
    screen.getByRole("button", { name: "Sales · Available" })
  ).toBeInTheDocument();
  await u.click(screen.getByRole("button", { name: "Save the access" }));

  await waitFor(() =>
    expect(requestBody(fetchMock, "PUT", `${URL_DETAIL}/availability`)).toEqual(
      {
        state: null,
        group_settings: [{ group_id: 3, state: "available" }],
        added_user_ids: [],
        removed_user_ids: [],
      }
    )
  );
});

test("a Save sends only this admin's group and user edits over a refetch", async () => {
  mockGlobalHolder = true;
  mockGroups = [
    { id: 3, name: "Sales" },
    { id: 4, name: "Ops" },
  ];
  const fetchMock = mockFetch({
    [`PUT ${URL_DETAIL}/availability`]: makeDetail(),
    [USERS]: [
      { id: "u1", email: "bo@example.com" },
      { id: "u2", email: "al@example.com" },
    ],
    "/api/admin/integrations": [],
    "/api/integrations": [],
  });
  const stored = makeDetail({
    group_settings: [
      { group_id: 3, group_name: "Sales", state: "required" },
      { group_id: 4, group_name: "Ops", state: "off" },
    ],
    user_grants: [{ user_id: "u1", email: "bo@example.com" }],
  });
  const u = user();
  const { rerender } = render(
    <IntegrationAccessSection integration={stored} />
  );
  await u.click(screen.getByRole("button", { name: /^Sales · / }));
  await u.click(screen.getByRole("option", { name: /^Available/ }));
  await u.click(
    await screen.findByRole("button", { name: "Remove bo@example.com" })
  );

  // A refetch brings the changes of another admin.
  rerender(
    <IntegrationAccessSection
      integration={makeDetail({
        state: "off",
        group_settings: [
          { group_id: 3, group_name: "Sales", state: "required" },
          { group_id: 4, group_name: "Ops", state: "available" },
        ],
        user_grants: [
          { user_id: "u1", email: "bo@example.com" },
          { user_id: "u2", email: "al@example.com" },
        ],
      })}
    />
  );
  expect(
    screen.getByRole("button", { name: "Ops · Available" })
  ).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Sales · Available" })
  ).toBeInTheDocument();
  expect(screen.queryByText("bo@example.com")).not.toBeInTheDocument();
  expect(screen.getByText("al@example.com")).toBeInTheDocument();
  await u.click(screen.getByRole("button", { name: "Save the access" }));

  await waitFor(() =>
    expect(requestBody(fetchMock, "PUT", `${URL_DETAIL}/availability`)).toEqual(
      {
        state: null,
        group_settings: [{ group_id: 3, state: "available" }],
        added_user_ids: [],
        removed_user_ids: ["u1"],
      }
    )
  );
});

test("two admins' user saves keep each other's grants", async () => {
  mockGlobalHolder = true;
  const fetchMock = mockFetch({
    [`PUT ${URL_DETAIL}/availability`]: makeDetail(),
    [USERS]: [
      { id: "u1", email: "bo@example.com" },
      { id: "u3", email: "cy@example.com" },
    ],
    "/api/admin/integrations": [],
    "/api/integrations": [],
  });
  // This page loaded before another admin gave the integration to u2.
  render(
    <IntegrationAccessSection
      integration={makeDetail({
        user_grants: [{ user_id: "u1", email: "bo@example.com" }],
      })}
    />
  );
  const u = user();
  await u.click(
    await screen.findByRole("button", { name: "Remove bo@example.com" })
  );
  await u.type(screen.getByPlaceholderText(copy.access.users.add), "cy");
  await u.click(await screen.findByRole("option", { name: /cy@example.com/ }));
  await u.click(screen.getByRole("button", { name: "Save the access" }));

  // Only this admin's own change goes out, so u2's grant stays.
  await waitFor(() =>
    expect(requestBody(fetchMock, "PUT", `${URL_DETAIL}/availability`)).toEqual(
      {
        state: null,
        group_settings: [],
        added_user_ids: ["u3"],
        removed_user_ids: ["u1"],
      }
    )
  );
});

test("a user removed and then added back keeps the grant", async () => {
  mockGlobalHolder = true;
  const fetchMock = mockFetch({
    [`PUT ${URL_DETAIL}/availability`]: makeDetail(),
    [USERS]: [{ id: "u1", email: "bo@example.com" }],
    "/api/admin/integrations": [],
    "/api/integrations": [],
  });
  render(
    <IntegrationAccessSection
      integration={makeDetail({
        state: "off",
        user_grants: [{ user_id: "u1", email: "bo@example.com" }],
      })}
    />
  );
  const u = user();
  await u.click(
    await screen.findByRole("button", { name: "Remove bo@example.com" })
  );
  await u.type(screen.getByPlaceholderText(copy.access.users.add), "bo");
  await u.click(await screen.findByRole("option", { name: /bo@example.com/ }));
  await u.click(screen.getByRole("combobox", { name: "Access of Linear" }));
  await u.click(screen.getByRole("option", { name: /^Available/ }));
  await u.click(screen.getByRole("button", { name: "Save the access" }));

  await waitFor(() =>
    expect(requestBody(fetchMock, "PUT", `${URL_DETAIL}/availability`)).toEqual(
      {
        state: "available",
        group_settings: [],
        added_user_ids: [],
        removed_user_ids: [],
      }
    )
  );
});

test.each<[string, Partial<AdminIntegrationDetail>, boolean]>([
  ["Available", { state: "available" }, false],
  ["Required", { state: "required" }, false],
  ["Restricted", { state: "off" }, true],
  [
    "Available with a group at Restricted",
    {
      state: "available",
      group_settings: [{ group_id: 3, group_name: "Sales", state: "off" }],
    },
    true,
  ],
  [
    "Required with a user grant",
    {
      state: "required",
      user_grants: [{ user_id: "u1", email: "bo@example.com" }],
    },
    true,
  ],
])(
  "with access %s, Access shows Users only when a grant changes access",
  async (_label, overrides, shown) => {
    mockGlobalHolder = true;
    const fetchMock = mockFetch({ [USERS]: [] });
    render(<IntegrationAccessSection integration={makeDetail(overrides)} />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(screen.queryByText(copy.access.users.title) !== null).toBe(shown);
    expect(screen.queryByPlaceholderText(copy.access.users.add) !== null).toBe(
      shown
    );
  }
);

test("Access shows Users once the organization access is Restricted", async () => {
  mockGlobalHolder = true;
  mockFetch({ [USERS]: [] });
  const u = user();
  render(
    <IntegrationAccessSection
      integration={makeDetail({ state: "available" })}
    />
  );
  expect(screen.queryByText(copy.access.users.title)).toBeNull();
  await u.click(screen.getByRole("combobox", { name: "Access of Linear" }));
  await u.click(screen.getByRole("option", { name: /^Restricted/ }));
  expect(screen.getByText(copy.access.users.title)).toBeInTheDocument();
  expect(
    screen.getByPlaceholderText(copy.access.users.add)
  ).toBeInTheDocument();
});

test("the access field reads Access, and No users and the user pills share one slot above Add users", async () => {
  mockGlobalHolder = true;
  mockFetch({
    [USERS]: [
      { id: "u1", email: "bo@example.com" },
      { id: "u2", email: "ana@example.com" },
    ],
  });
  const u = user();
  render(
    <IntegrationAccessSection
      integration={makeDetail({
        state: "off",
        user_grants: [{ user_id: "u1", email: "bo@example.com" }],
      })}
    />
  );
  const access = screen.getByRole("region", { name: copy.access.title });
  // The field reads Access, not the Organization of the sign-in tabs.
  expect(within(access).getByText("Access")).toBeVisible();
  expect(within(access).queryByText("Organization")).not.toBeInTheDocument();
  // One row of pills tall, so the empty text and the first pill take the
  // same room.
  const slot = screen.getByRole("group", { name: copy.access.users.title });
  expect(slot).toHaveStyle({ minHeight: "1.5rem" });
  const picker = screen.getByPlaceholderText(copy.access.users.add);
  expect(
    slot.compareDocumentPosition(picker) & Node.DOCUMENT_POSITION_FOLLOWING
  ).toBeTruthy();

  // A saved and a staged user are the same compact chip.
  const pillOf = (email: string) =>
    within(slot).getByText(email).closest(".opal-tag");
  expect(pillOf("bo@example.com")).not.toBeNull();
  await u.type(picker, "ana");
  await u.click(await screen.findByRole("option", { name: /ana@example.com/ }));
  expect(screen.getByRole("group", { name: copy.access.users.title })).toBe(
    slot
  );
  expect(pillOf("ana@example.com")).not.toBeNull();
  expect(
    pillOf("ana@example.com")?.contains(
      within(slot).getByRole("button", { name: "Remove ana@example.com" })
    )
  ).toBe(true);

  await u.click(
    within(slot).getByRole("button", { name: "Remove ana@example.com" })
  );
  await u.click(
    within(slot).getByRole("button", { name: "Remove bo@example.com" })
  );
  const empty = within(slot).getByText(copy.access.users.empty);
  expect(empty).toBeVisible();
  expect(empty.closest(".opal-tag")).toBeNull();
  expect(slot.querySelectorAll(".opal-tag")).toHaveLength(0);
});

test("the Access, Groups and Users labels share one field-label style", async () => {
  mockGlobalHolder = true;
  mockGroups = [{ id: 3, name: "Sales" }];
  const fetchMock = mockFetch({ [USERS]: [] });
  render(
    <IntegrationAccessSection integration={makeDetail({ state: "off" })} />
  );
  await waitFor(() => expect(fetchMock).toHaveBeenCalled());
  const access = screen.getByRole("region", { name: copy.access.title });
  const labels = [
    copy.access.everyone,
    copy.access.groups.title,
    copy.access.users.title,
  ].map((label) => within(access).getByText(label));
  const descriptions = [
    copy.access.description,
    copy.access.groups.description,
    copy.access.users.description,
  ].map((description) => within(access).getByText(description));
  for (const label of labels) {
    expect(label).toHaveClass("font-main-ui-action");
    expect(label.className).toBe(labels[0]?.className);
  }
  for (const description of descriptions) {
    expect(description.className).toBe(descriptions[0]?.className);
  }
});

test("a group pill opens Restricted, Available and Required, and a pick changes its setting", async () => {
  mockGlobalHolder = true;
  mockGroups = [{ id: 3, name: "Sales" }];
  mockFetch({
    [URL_DETAIL]: makeDetail({
      group_settings: [{ group_id: 3, group_name: "Sales", state: "required" }],
    }),
    [USERS]: [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();

  const pill = await view.findByRole("button", { name: "Sales · Required" });
  expect(pill.closest(".opal-tag")).not.toBeNull();
  await u.click(pill);
  const options = await screen.findAllByRole("option");
  expect(options.map((option) => option.textContent)).toEqual([
    `Restricted${copy.access.off}`,
    `Available${copy.access.available}`,
    `Required${copy.access.required}`,
  ]);
  // A group setting replaces the organization one, also a stricter one.
  expect(
    options.filter((option) => option.getAttribute("aria-disabled") === "true")
  ).toEqual([]);
  await u.click(screen.getByRole("option", { name: /^Restricted/ }));
  expect(
    view.getByRole("button", { name: "Sales · Restricted" })
  ).toBeInTheDocument();
  await u.click(
    view.getByRole("button", { name: "Remove Sales · Restricted" })
  );
  expect(view.queryByText(/^Sales · /)).not.toBeInTheDocument();
  expect(
    within(
      view.getByRole("group", { name: copy.access.groups.title })
    ).getByText(copy.access.groups.empty)
  ).toBeVisible();
});

test("Groups and Users share one structure: a label, a one-pill-tall slot of pills or empty text, and the picker below", async () => {
  mockGlobalHolder = true;
  mockGroups = [{ id: 3, name: "Sales" }];
  const fetchMock = mockFetch({
    [USERS]: [{ id: "u1", email: "bo@example.com" }],
  });
  const u = user();
  render(
    <IntegrationAccessSection integration={makeDetail({ state: "off" })} />
  );
  await waitFor(() => expect(fetchMock).toHaveBeenCalled());
  const lists = [
    {
      slot: screen.getByRole("group", { name: copy.access.groups.title }),
      empty: copy.access.groups.empty,
      picker: screen.getByPlaceholderText(copy.access.groups.add),
    },
    {
      slot: screen.getByRole("group", { name: copy.access.users.title }),
      empty: copy.access.users.empty,
      picker: screen.getByPlaceholderText(copy.access.users.add),
    },
  ];
  const [groups, users] = lists;
  expect(groups?.slot.className).toBe(users?.slot.className);
  for (const { slot, empty, picker } of lists) {
    expect(slot).toHaveStyle({ minHeight: "1.5rem" });
    const text = within(slot).getByText(empty);
    expect(text.tagName).toBe("P");
    expect(text).toHaveClass("font-secondary-body", "text-text-03");
    expect(
      slot.compareDocumentPosition(picker) & Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
  }
  expect(
    within(groups!.slot).getByText(copy.access.groups.empty).className
  ).toBe(within(users!.slot).getByText(copy.access.users.empty).className);

  await u.click(groups!.picker);
  await u.click(await screen.findByRole("option", { name: /^Sales/ }));
  await u.type(users!.picker, "bo");
  await u.click(await screen.findByRole("option", { name: /bo@example.com/ }));
  const groupPill = within(groups!.slot)
    .getByText("Sales · Available")
    .closest(".opal-tag");
  const userPill = within(users!.slot)
    .getByText("bo@example.com")
    .closest(".opal-tag");
  expect(groupPill).not.toBeNull();
  expect(userPill).not.toBeNull();
  // The same remove control on both.
  const groupRemove = within(groups!.slot).getByRole("button", {
    name: "Remove Sales · Available",
  });
  const userRemove = within(users!.slot).getByRole("button", {
    name: "Remove bo@example.com",
  });
  expect(groupPill?.contains(groupRemove)).toBe(true);
  expect(userPill?.contains(userRemove)).toBe(true);
  expect(groupRemove.className).toBe(userRemove.className);

  await u.click(groupRemove);
  await u.click(userRemove);
  expect(
    within(groups!.slot).getByText(copy.access.groups.empty)
  ).toBeVisible();
  expect(within(users!.slot).getByText(copy.access.users.empty)).toBeVisible();
});

test("a Required organization setting keeps the groups, and a new group starts Available", async () => {
  mockGlobalHolder = true;
  mockGroups = [{ id: 3, name: "Sales" }];
  mockFetch({ [USERS]: [] });
  const u = user();
  render(
    <IntegrationAccessSection integration={makeDetail({ state: "required" })} />
  );
  await u.click(screen.getByPlaceholderText(copy.access.groups.add));
  await u.click(await screen.findByRole("option", { name: /^Sales/ }));
  expect(
    screen.getByRole("button", { name: "Sales · Available" })
  ).toBeInTheDocument();
});

test("unsaved access edits ask before the page unloads", async () => {
  mockGlobalHolder = true;
  mockFetch({ [USERS]: [] });
  const u = user();
  render(
    <IntegrationAccessSection
      integration={makeDetail({ state: "available" })}
    />
  );
  const leaveIsBlocked = () => {
    const unload = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(unload);
    return unload.defaultPrevented;
  };
  expect(leaveIsBlocked()).toBe(false);
  await u.click(screen.getByRole("combobox", { name: "Access of Linear" }));
  await u.click(screen.getByRole("option", { name: /^Restricted/ }));
  expect(leaveIsBlocked()).toBe(true);
});

test("the overview sums up the access, and Edit access opens the Access section", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({
      user_grants: [{ user_id: "u1", email: "bo@example.com" }],
      group_settings: [
        { group_id: 3, group_name: "Sales", state: "required" },
        { group_id: 4, group_name: "Ops", state: "off" },
      ],
    }),
    [USERS]: [],
  });
  const u = user();
  open();
  const view = await inPanel();
  expect(
    await view.findByText("Available · 2 group settings · 1 user")
  ).toBeInTheDocument();
  // The overview has no access form and no user list.
  expect(view.queryByText("bo@example.com")).not.toBeInTheDocument();
  expect(
    view.queryByRole("button", { name: "Save the access" })
  ).not.toBeInTheDocument();

  await u.click(view.getByRole("button", { name: copy.access.edit }));
  expect(window.location.search).toBe("?tab=configuration");
  const configuration = await inPanel();
  await waitFor(() =>
    expect(configuration.getByLabelText(copy.access.title)).toHaveFocus()
  );
  expect(Element.prototype.scrollIntoView).toHaveBeenLastCalledWith({
    block: "start",
    behavior: "smooth",
  });
  expect(
    jest.mocked(Element.prototype.scrollIntoView).mock.contexts.at(-1)
  ).toBe(configuration.getByLabelText(copy.access.title));
  expect(
    configuration.getByRole("combobox", { name: "Access of Linear" })
  ).toBeInTheDocument();
});

test("a user who cannot change the access reads the summary with no Edit access", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({
      can_manage: false,
      group_settings: [{ group_id: 3, group_name: "Sales", state: "required" }],
    }),
  });
  open();
  const view = await inPanel();
  expect(
    await view.findByText("Available · 1 group setting")
  ).toBeInTheDocument();
  expect(
    view.queryByRole("button", { name: copy.access.edit })
  ).not.toBeInTheDocument();
});

test("a user who cannot change the access reads the groups and users on Configuration", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({
      can_manage: false,
      group_settings: [{ group_id: 3, group_name: "Sales", state: "required" }],
      user_grants: [{ user_id: "u1", email: "bo@example.com" }],
    }),
  });
  open("configuration");
  const view = await inPanel();
  const access = await view.findByRole("region", { name: copy.access.title });
  expect(
    within(access).getByText("Sales · Required").closest(".opal-tag")
  ).not.toBeNull();
  expect(
    within(access).queryByRole("button", { name: /^Sales · / })
  ).not.toBeInTheDocument();
  expect(
    within(access).queryByPlaceholderText(copy.access.groups.add)
  ).not.toBeInTheDocument();
  expect(
    within(access).getByText("bo@example.com").closest(".opal-tag")
  ).not.toBeNull();
  // Groups and Users are one block: one line sets them apart, none between.
  expect(access.querySelectorAll(".opal-divider-line")).toHaveLength(1);
  expect(
    within(access).queryByRole("button", { name: /^Remove Sales/ })
  ).not.toBeInTheDocument();
  expect(
    within(access).queryByRole("button", { name: "Remove bo@example.com" })
  ).not.toBeInTheDocument();
  expect(
    within(access).queryByRole("button", { name: "Save the access" })
  ).not.toBeInTheDocument();
  // A viewer cannot give access, so the page loads no users to pick.
  expect(
    fetchMock.mock.calls.some(([url]) => String(url).startsWith("/api/users"))
  ).toBe(false);
});

test("a user who cannot change the access reads the access for everyone on Configuration", async () => {
  mockFetch({ [URL_DETAIL]: makeDetail({ can_manage: false }) });
  open("configuration");
  const view = await inPanel();
  const access = await view.findByRole("region", { name: copy.access.title });
  const select = within(access).getByRole("combobox", {
    name: "Access of Linear",
  });
  expect(select).toHaveValue("Available");
  expect(select).toBeDisabled();
});

test("Overview lists the facts in order, with the organization account of a shared sign-in", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({
      auth_mode: "shared",
      auth_method: "oauth2",
      organization_status: {
        state: "connected",
        reason: null,
        uses_organization_connection: true,
      },
    }),
  });
  open();
  const view = await inPanel();
  const facts = await view.findByRole("region", {
    name: detailCopy.overview.facts,
  });
  const labels = [
    detailCopy.overview.type,
    detailCopy.overview.signIn,
    detailCopy.configuration.organization.title,
    copy.access.title,
    detailCopy.overview.createdBy,
  ];
  const all = [...facts.querySelectorAll("*")];
  const positions = labels.map((label) =>
    all.indexOf(within(facts).getByText(label))
  );
  expect(positions).toEqual([...positions].sort((a, b) => a - b));
  expect(within(facts).getByText("Connected")).toBeInTheDocument();
});

test("Overview has no organization account fact for an own sign-in", async () => {
  mockFetch({ [URL_DETAIL]: makeDetail() });
  open();
  const view = await inPanel();
  await view.findByText(detailCopy.overview.type);
  expect(
    view.queryByText(detailCopy.configuration.organization.title)
  ).not.toBeInTheDocument();
});

test("Overview mutes No description, and stacks the facts under the other cards on a narrow screen", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({ description: null, can_manage: false }),
  });
  open();
  const view = await inPanel();
  const empty = await view.findByText(messages.customize.detail.noDescription);
  expect(empty).toHaveClass("text-text-03");
  const column = view
    .getByRole("region", { name: detailCopy.overview.facts })
    .closest(".basis-full");
  expect(column).toHaveClass("lg:basis-0");
});

test("the header test button reads Test Connection", async () => {
  mockFetch({ [URL_DETAIL]: makeDetail() });
  open();
  expect(
    await screen.findByRole("button", { name: "Test the connection of Linear" })
  ).toHaveTextContent(detailCopy.testConnection);
});

test("Configuration sections have names and no visible titles", async () => {
  mockFetch({ [URL_DETAIL]: makeDetail(), [USERS]: [] });
  open("configuration");
  const view = await inPanel();
  for (const name of [copy.signIn.title, copy.access.title])
    expect(await view.findByRole("region", { name })).toBeInTheDocument();
  expect(view.queryByText(copy.signIn.title)).not.toBeInTheDocument();
  // Access shows once: the label of its access field, not a card title.
  expect(view.getAllByText(copy.access.title)).toHaveLength(1);
});

test("an integration that is off has Delete and no Turn on", async () => {
  mockFetch({ [URL_DETAIL]: makeDetail({ state: "off" }) });
  open();
  expect(
    await screen.findByRole("button", { name: "Delete integration" })
  ).toBeEnabled();
  expect(screen.queryByText("Turn on")).not.toBeInTheDocument();
});

test("the header has no access badge: the Overview's access shows it", async () => {
  mockFetch({ [URL_DETAIL]: makeDetail({ state: "required" }) });
  open();
  await screen.findByRole("button", { name: "Delete integration" });
  expect(
    screen.queryByText("Required", { selector: "[data-opal-content-title]" })
  ).not.toBeInTheDocument();
});

test("shows Needs setup beside the title, and on Overview what the setup needs with a button to Configuration", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({
      setup_reason: "missing_client",
    }),
  });
  const u = user();
  open();
  const view = await inPanel();
  const card = await view.findByText("Needs setup", {
    selector: "[data-opal-content-title]",
  });
  // The badge beside the title and the Overview card.
  expect(
    screen.getAllByText("Needs setup", {
      selector: "[data-opal-content-title]",
    })
  ).toHaveLength(2);
  expect(
    within(screen.getByLabelText("admin-page-title")).getByText("Needs setup", {
      selector: "[data-opal-content-title]",
    })
  ).toBeInTheDocument();
  expect(card).toBeInTheDocument();
  expect(
    view.getByText("Add the OAuth client ID and secret.")
  ).toBeInTheDocument();

  await u.click(
    view.getByRole("button", { name: detailCopy.overview.openConfiguration })
  );
  expect(window.location.search).toBe("?tab=configuration");
});

test("while setup is not done, an admin removes users and lowers access", async () => {
  mockGlobalHolder = true;
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({
      state: "required",
      setup_reason: "missing_client",
      group_settings: [{ group_id: 3, group_name: "Sales", state: "required" }],
      user_grants: [{ user_id: "u1", email: "bo@example.com" }],
    }),
    [`PUT ${URL_DETAIL}/availability`]: makeDetail(),
    [USERS]: [{ id: "u1", email: "bo@example.com" }],
    "/api/admin/integrations": [],
    "/api/integrations": [],
  });
  mockGroups = [{ id: 3, name: "Sales" }];
  const u = user();
  open("configuration");
  const view = await inPanel();

  await u.click(
    await view.findByRole("button", { name: "Remove bo@example.com" })
  );
  await u.click(view.getByRole("combobox", { name: "Access of Linear" }));
  await u.click(screen.getByRole("option", { name: /^Available/ }));
  await u.click(view.getByRole("button", { name: /^Sales · / }));
  await u.click(screen.getByRole("option", { name: /^Restricted/ }));
  await u.click(view.getByRole("button", { name: "Save the access" }));

  await waitFor(() =>
    expect(requestBody(fetchMock, "PUT", `${URL_DETAIL}/availability`)).toEqual(
      {
        state: "available",
        group_settings: [{ group_id: 3, state: "off" }],
        added_user_ids: [],
        removed_user_ids: ["u1"],
      }
    )
  );
});

/** Opens a select or a group pill and returns its option. */
async function accessOption(
  u: ReturnType<typeof user>,
  trigger: HTMLElement,
  name: RegExp
): Promise<HTMLElement> {
  await u.click(trigger);
  return screen.getByRole("option", { name });
}

test.each([
  ["missing_client", null],
  [
    "organization_not_connected",
    {
      state: "not_set_up",
      reason: null,
      uses_organization_connection: false,
    } as const,
  ],
  [
    "organization_not_connected",
    {
      state: "needs_reconnect",
      reason: null,
      uses_organization_connection: false,
    } as const,
  ],
  ["needs_own_client", null],
] as const)(
  "with setup reason %s and organization status %o, more access is off with its reason, with no notice",
  async (setupReason, organizationStatus) => {
    mockGlobalHolder = true;
    mockFetch({ [USERS]: [] });
    const u = user();
    render(
      <IntegrationAccessSection
        integration={makeDetail({
          state: "available",
          setup_reason: setupReason,
          organization_status: organizationStatus,
        })}
      />
    );
    const access = await screen.findByRole("combobox", {
      name: "Access of Linear",
    });

    expect(
      screen.queryByText("You can give more access after the setup is done.")
    ).not.toBeInTheDocument();
    expect(screen.queryByText(copy.access.needsSetup)).not.toBeInTheDocument();
    const required = await accessOption(u, access, /^Required/);
    expect(required).toHaveAttribute("aria-disabled", "true");
    expect(
      screen.getByRole("option", { name: /^Restricted/ })
    ).not.toHaveAttribute("aria-disabled", "true");
    await u.hover(required);
    expect(await screen.findByRole("tooltip")).toHaveTextContent(
      copy.access.needsSetup
    );
  }
);

test("after the setup, every access choice is on", async () => {
  mockGlobalHolder = true;
  mockFetch({ [USERS]: [] });
  const u = user();
  render(
    <IntegrationAccessSection
      integration={makeDetail({ state: "available", setup_reason: null })}
    />
  );
  const access = await screen.findByRole("combobox", {
    name: "Access of Linear",
  });

  const required = await accessOption(u, access, /^Required/);
  expect(required).not.toHaveAttribute("aria-disabled", "true");
});

test("while setup is not done, a group gets no more than its saved setting, and a new user grant is off", async () => {
  mockGlobalHolder = true;
  mockGroups = [{ id: 3, name: "Sales" }];
  mockFetch({ [USERS]: [{ id: "u2", email: "al@example.com" }] });
  const u = user();
  render(
    <IntegrationAccessSection
      integration={makeDetail({
        state: "off",
        setup_reason: "missing_client",
        group_settings: [{ group_id: 3, group_name: "Sales", state: "off" }],
      })}
    />
  );

  const sales = await screen.findByRole("button", { name: /^Sales · / });
  const available = await accessOption(u, sales, /^Available/);
  expect(available).toHaveAttribute("aria-disabled", "true");
  await u.hover(available);
  expect(await screen.findByRole("tooltip")).toHaveTextContent(
    copy.access.needsSetup
  );
  await u.keyboard("{Escape}");

  await u.type(await screen.findByPlaceholderText(copy.access.users.add), "al");
  expect(
    await screen.findByRole("option", { name: /al@example.com/ })
  ).toHaveAttribute("aria-disabled", "true");
});

test("while setup is not done, a group remove that would give more access has no remove button", async () => {
  mockGlobalHolder = true;
  mockGroups = [{ id: 3, name: "Sales" }];
  mockFetch({ [USERS]: [] });
  render(
    <IntegrationAccessSection
      integration={makeDetail({
        state: "available",
        setup_reason: "missing_client",
        group_settings: [
          { group_id: 3, group_name: "Sales", state: "off" },
          { group_id: 4, group_name: "Ops", state: "required" },
        ],
      })}
    />
  );

  await screen.findByRole("button", { name: /^Sales · / });
  expect(
    screen.queryByRole("button", { name: /^Remove Sales/ })
  ).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: /^Remove Ops/ })).toBeEnabled();
});

test("while setup is not done, a new group starts Restricted under a Restricted organization setting", async () => {
  mockGlobalHolder = true;
  mockGroups = [{ id: 3, name: "Sales" }];
  mockFetch({ [USERS]: [] });
  const u = user();
  render(
    <IntegrationAccessSection
      integration={makeDetail({ state: "off", setup_reason: "missing_client" })}
    />
  );

  await u.click(await screen.findByPlaceholderText(copy.access.groups.add));
  await u.click(await screen.findByRole("option", { name: /^Sales/ }));

  expect(
    screen.getByRole("button", { name: "Sales · Restricted" })
  ).toBeInTheDocument();
});

test("while setup is not done, a user whose saved grant is removed can be added back", async () => {
  mockGlobalHolder = true;
  mockFetch({ [USERS]: [{ id: "u1", email: "bo@example.com" }] });
  const u = user();
  render(
    <IntegrationAccessSection
      integration={makeDetail({
        state: "off",
        setup_reason: "missing_client",
        user_grants: [{ user_id: "u1", email: "bo@example.com" }],
      })}
    />
  );

  await u.click(
    await screen.findByRole("button", { name: "Remove bo@example.com" })
  );
  await u.type(screen.getByPlaceholderText(copy.access.users.add), "bo");

  expect(
    await screen.findByRole("option", { name: /bo@example.com/ })
  ).not.toHaveAttribute("aria-disabled", "true");
});

test("while setup is not done, an organization setting that would give a removed group more access is off", async () => {
  mockGlobalHolder = true;
  mockGroups = [{ id: 3, name: "Sales" }];
  mockFetch({ [USERS]: [] });
  const u = user();
  render(
    <IntegrationAccessSection
      integration={makeDetail({
        state: "available",
        setup_reason: "missing_client",
        group_settings: [{ group_id: 3, group_name: "Sales", state: "off" }],
      })}
    />
  );
  const access = await screen.findByRole("combobox", {
    name: "Access of Linear",
  });
  await u.click(access);
  await u.click(screen.getByRole("option", { name: /^Restricted/ }));
  await u.click(screen.getByRole("button", { name: /^Remove Sales/ }));

  // Without its own setting, Sales would get Available.
  const available = await accessOption(u, access, /^Available/);
  expect(available).toHaveAttribute("aria-disabled", "true");
});

test("deletes the integration after a confirmation", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail(),
    [`DELETE ${URL_DETAIL}`]: null,
    "/api/admin/integrations": [],
  });
  const u = user();
  open();
  const view = await inPanel();
  await view.findByText("Manage issues");
  const remove = screen.getByRole("button", { name: "Delete integration" });
  // An icon button: the trash icon, with the label in the tooltip.
  expect(remove).toHaveTextContent("");
  expect(remove.querySelector("svg")).not.toBeNull();
  await u.hover(remove);
  expect(await screen.findByRole("tooltip")).toHaveTextContent(
    "Delete integration"
  );
  await u.click(remove);
  const dialog = within(await screen.findByRole("dialog"));
  expect(dialog.getByText("Delete Linear?")).toBeInTheDocument();
  await u.click(dialog.getByRole("button", { name: "Delete" }));
  await waitFor(() =>
    expect(window.location.pathname).toBe("/admin/integrations")
  );
  expect(
    fetchMock.mock.calls.some(
      ([input, init]) =>
        String(input) === URL_DETAIL && init?.method === "DELETE"
    )
  ).toBe(true);
});

test("disables the controls when the admin cannot manage it", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({ can_manage: false, can_delete: false }),
  });
  open();
  const view = await inPanel();
  expect(
    await view.findByText(detailCopy.overview.readOnly)
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: /^More actions for / })
  ).not.toBeInTheDocument();
});

test("hides Delete for an app that Onyx provides", async () => {
  mockFetch({ [URL_DETAIL]: makeDetail({ can_delete: false }) });
  open();
  const view = await inPanel();
  await view.findByText("Manage issues");
  expect(
    screen.queryByRole("button", { name: detailCopy.overview.delete.label })
  ).not.toBeInTheDocument();
});

test("the Sign-in footer and its note show only with a change, and Cancel restores the saved sign-in and hides them, with no request", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail(),
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const section = view.getByRole("region", { name: copy.signIn.title });
  const clientId = await within(section).findByRole("textbox", {
    name: copy.signIn.oauth.clientId,
  });
  const note = detailCopy.configuration.signIn.description;
  expect(
    within(section).queryByRole("button", { name: copy.add.cancel })
  ).not.toBeInTheDocument();
  expect(
    within(section).queryByRole("button", { name: "Save the sign-in" })
  ).not.toBeInTheDocument();
  expect(within(section).queryByText(note)).not.toBeInTheDocument();

  await u.type(clientId, "-2");
  expect(within(section).getByText(note)).toBeVisible();
  expect(
    within(section).getByRole("button", { name: "Save the sign-in" })
  ).toBeEnabled();
  await u.click(within(section).getByRole("button", { name: copy.add.cancel }));

  // Cancel mounts the section again, with the saved sign-in.
  const restored = view.getByRole("region", { name: copy.signIn.title });
  expect(
    within(restored).getByRole("textbox", { name: copy.signIn.oauth.clientId })
  ).toHaveValue("client-1");
  expect(
    within(restored).queryByRole("button", { name: copy.add.cancel })
  ).not.toBeInTheDocument();
  expect(
    within(restored).queryByRole("button", { name: "Save the sign-in" })
  ).not.toBeInTheDocument();
  expect(within(restored).queryByText(note)).not.toBeInTheDocument();
  expect(
    fetchMock.mock.calls.some(([, init]) => init?.method === "PATCH")
  ).toBe(false);
  const unload = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(unload);
  expect(unload.defaultPrevented).toBe(false);
});

test("Configuration shows Access, then Sign-in, then a folded Advanced section last", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail(),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  open("configuration");
  const view = await inPanel();
  const signIn = await view.findByRole("region", { name: copy.signIn.title });
  const access = view.getByRole("region", { name: copy.access.title });
  const advanced = view.getByRole("region", { name: copy.add.advanced });
  expect(
    access.compareDocumentPosition(signIn) & Node.DOCUMENT_POSITION_FOLLOWING
  ).toBeTruthy();
  expect(
    signIn.compareDocumentPosition(advanced) & Node.DOCUMENT_POSITION_FOLLOWING
  ).toBeTruthy();
  // The sign-in itself has no fold; its client options are in Advanced.
  expect(
    within(signIn).queryByRole("button", { name: /^Expand/ })
  ).not.toBeInTheDocument();
  expect(
    within(advanced).getByRole("button", { name: "Expand Advanced" })
  ).toBeVisible();
  expect(
    view.queryByRole("textbox", { name: copy.signIn.oauth.scopes.title })
  ).not.toBeInTheDocument();
});

test("Advanced holds the entered client's fields and the transport, and Save and Cancel sit in its footer", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail(),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const advanced = await view.findByRole("region", { name: copy.add.advanced });
  await openAdvanced(u, within(advanced));
  expect(
    within(advanced).getByRole("textbox", {
      name: copy.signIn.oauth.scopes.title,
    })
  ).toHaveValue("read");
  expect(
    within(advanced).getByRole("combobox", {
      name: copy.signIn.oauth.clientAuthentication.title,
    })
  ).toHaveValue(copy.signIn.oauth.clientAuthentication.body);
  const transport = within(advanced).getByRole("combobox", {
    name: copy.add.mcp.transport.title,
  });
  const save = () =>
    within(advanced).queryByRole("button", {
      name: "Save the advanced settings",
    });
  expect(save()).not.toBeInTheDocument();

  await u.click(transport);
  await u.click(
    screen.getByRole("option", { name: copy.add.mcp.transport.sse })
  );
  // The header names only the section, not the changed values.
  expect(within(advanced).getByText(copy.add.advanced)).toBeVisible();
  expect(save()).toBeEnabled();
  await u.click(
    within(advanced).getByRole("button", { name: copy.add.cancel })
  );
  expect(transport).toHaveValue(copy.add.mcp.transport.streamableHttp);
  expect(save()).not.toBeInTheDocument();
  expect(
    within(advanced).queryByRole("button", { name: copy.add.cancel })
  ).not.toBeInTheDocument();
});

test("the sign-in note sits at the start of the footer row, before Save, with no Check Server", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail(),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const section = await view.findByRole("region", { name: copy.signIn.title });
  await u.type(
    within(section).getByRole("textbox", { name: copy.signIn.oauth.clientId }),
    "-2"
  );
  const note = within(section).getByText(
    detailCopy.configuration.signIn.description
  );
  const save = within(section).getByRole("button", {
    name: "Save the sign-in",
  });
  // One row: the note, then the controls.
  const row = note.closest(".flex-row");
  expect(row).toContainElement(save);
  expect(
    note.compareDocumentPosition(save) & Node.DOCUMENT_POSITION_FOLLOWING
  ).toBeTruthy();
  expect(
    screen.queryByRole("button", { name: /Check Server/ })
  ).not.toBeInTheDocument();
});

test("saves the sign-in settings", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail(),
    [`PATCH ${URL_DETAIL}`]: makeDetail(),
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const clientId = await view.findByRole("textbox", {
    name: copy.signIn.oauth.clientId,
  });
  expect(clientId).toHaveValue("client-1");
  // The stored secret shows masked, and an unchanged one saves masked, which
  // the server keeps.
  expect(view.getByText("abcd...wxyz")).toBeInTheDocument();
  await u.type(clientId, "-2");
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);

  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toEqual({
      auth_mode: "individual",
      auth_method: "oauth2",
      header_template: null,
      oauth_client: {
        provider_mode: "manual",
        authorization_url: "https://linear.app/oauth/authorize",
        token_url: "https://api.linear.app/oauth/token",
        scopes: ["read"],
        additional_params: null,
        pkce: null,
        token_endpoint_auth_method: "client_secret_post",
        client_id: "client-1-2",
        client_secret: "abcd...wxyz",
      },
    })
  );
});

test("Always allow is set on the Actions tab, and the organization account sits in Sign-in", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({
      auth_mode: "shared",
      auth_method: "oauth2",
      organization_status: {
        state: "connected",
        reason: null,
        uses_organization_connection: true,
      },
    }),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const configuration = await inPanel();
  const row = await configuration.findByLabelText(
    detailCopy.configuration.organization.title
  );
  // The row is part of the Sign-in section.
  const section = configuration.getByLabelText(copy.signIn.title);
  expect(section).toContainElement(row);
  expect(
    configuration.queryByRole("switch", {
      name: detailCopy.actions.alwaysAllow.title,
    })
  ).not.toBeInTheDocument();

  await u.click(screen.getByRole("tab", { name: detailCopy.tabs.actions }));
  const actions = await inPanel();
  expect(
    await actions.findByRole("switch", {
      name: detailCopy.actions.alwaysAllow.title,
    })
  ).toBeChecked();
});

/** The member list, as the Customize pages read it. */
function MemberNames() {
  const { data } = useMemberIntegrations();
  return (
    <ul aria-label="Member integrations">
      {data?.map((integration) => (
        <li key={integration.id}>{integration.name}</li>
      ))}
    </ul>
  );
}

/** Edits the page title in place and commits the new name with Enter. */
async function renameInTitle(u: ReturnType<typeof user>, name: string) {
  const header = screen.getByLabelText("admin-page-title");
  await u.click(
    within(header).getByRole("button", { name: messages.opal.common.edit })
  );
  const field = within(header).getByRole("textbox");
  await u.clear(field);
  await u.type(field, name ? `${name}{Enter}` : "{Enter}");
}

/** Saves a new description on the Overview, which refetches the
 * integration, and comes back to the tab that was open. */
async function saveDescription(u: ReturnType<typeof user>, text: string) {
  const back = screen
    .getAllByRole("tab")
    .find((tab) => tab.getAttribute("aria-selected") === "true");
  await u.click(screen.getByRole("tab", { name: detailCopy.tabs.overview }));
  const view = await inPanel();
  await u.click(
    await view.findByRole("button", {
      name: detailCopy.overview.editDescription,
    })
  );
  const field = view.getByRole("textbox", { name: copy.add.description.title });
  await u.clear(field);
  await u.type(field, text);
  await u.click(view.getByRole("button", { name: "Save the description" }));
  await waitFor(() =>
    expect(
      view.queryByRole("button", { name: "Save the description" })
    ).not.toBeInTheDocument()
  );
  if (back) await u.click(back);
}

test("renames the integration in the page title, and the header and the member list show the new name", async () => {
  const toastSuccess = jest.spyOn(toast, "success");
  let name = "Linear";
  const fetchMock = mockFetch({
    [URL_DETAIL]: () => makeDetail({ name }),
    [`PATCH ${URL_DETAIL}`]: (init?: RequestInit) => {
      name = JSON.parse(String(init?.body)).name ?? name;
      return makeDetail({ name });
    },
    "/api/admin/integrations": [],
    "/api/integrations": () => [makeMemberIntegration({ id: 1, name })],
  });
  const u = user();
  window.history.replaceState(null, "", "/admin/integrations/1");
  render(
    <>
      <IntegrationDetailPage integrationId={1} />
      <MemberNames />
    </>
  );
  const members = screen.getByRole("list", { name: "Member integrations" });
  expect(await within(members).findByText("Linear")).toBeInTheDocument();
  await screen.findByRole("heading", { name: "Linear" });
  await renameInTitle(u, "Linear Issues");

  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toEqual({
      name: "Linear Issues",
    })
  );
  expect(toastSuccess).toHaveBeenCalledWith("Saved the details.");
  expect(await within(members).findByText("Linear Issues")).toBeInTheDocument();
  expect(
    await screen.findByRole("heading", { name: "Linear Issues" })
  ).toBeInTheDocument();
});

test("an empty name in the page title shows an inline error and keeps the field open", async () => {
  const toastError = jest.spyOn(toast, "error");
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail(),
    "/api/admin/integrations": [],
  });
  const u = user();
  open();
  await screen.findByRole("heading", { name: "Linear" });
  await renameInTitle(u, "");

  const header = screen.getByLabelText("admin-page-title");
  expect(await within(header).findByRole("alert")).toHaveTextContent(
    copy.add.name.required
  );
  expect(within(header).getByRole("textbox")).toHaveValue("");
  expect(toastError).not.toHaveBeenCalled();
  expect(
    fetchMock.mock.calls.some(([, init]) => init?.method === "PATCH")
  ).toBe(false);
});

test("a refused rename shows the reason under the title field and keeps the typed name", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail(),
    [`PATCH ${URL_DETAIL}`]: () =>
      new Response(
        JSON.stringify({ detail: "An integration named Jira exists." }),
        { status: 409 }
      ),
    "/api/admin/integrations": [],
  });
  const u = user();
  open();
  await screen.findByRole("heading", { name: "Linear" });
  await renameInTitle(u, "Jira");

  const header = screen.getByLabelText("admin-page-title");
  expect(await within(header).findByRole("alert")).toHaveTextContent(
    "An integration named Jira exists."
  );
  expect(within(header).getByRole("textbox")).toHaveValue("Jira");
});

test("the title field opens with the name unselected, and Save, Cancel or a click away decide", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail(),
    "/api/admin/integrations": [],
  });
  const u = user();
  open();
  await screen.findByRole("heading", { name: "Linear" });
  const header = screen.getByLabelText("admin-page-title");
  await u.click(
    within(header).getByRole("button", { name: messages.opal.common.edit })
  );
  await u.keyboard(" Issues");
  expect(within(header).getByRole("textbox")).toHaveValue("Linear Issues");
  expect(
    within(header).getByRole("button", { name: messages.opal.content.save })
  ).toBeInTheDocument();
  await u.click(
    within(header).getByRole("button", { name: messages.opal.content.cancel })
  );
  expect(within(header).queryByRole("textbox")).not.toBeInTheDocument();

  await u.click(
    within(header).getByRole("button", { name: messages.opal.common.edit })
  );
  await u.keyboard(" Issues");
  await u.click(screen.getByRole("tab", { name: detailCopy.tabs.actions }));
  expect(within(header).queryByRole("textbox")).not.toBeInTheDocument();
  expect(
    fetchMock.mock.calls.some(([, init]) => init?.method === "PATCH")
  ).toBe(false);
});

test("a user who cannot manage the integration has no title edit", async () => {
  mockFetch({ [URL_DETAIL]: makeDetail({ can_manage: false }) });
  open();
  const header = await screen.findByLabelText("admin-page-title");
  await within(header).findByText("Linear");
  expect(
    within(header).queryByRole("button", { name: messages.opal.common.edit })
  ).not.toBeInTheDocument();
});

test("offers the Onyx login sign-in for an MCP server", async () => {
  mockGlobalHolder = true;
  mockFetch({
    [URL_DETAIL]: makeDetail({
      auth_mode: "individual",
      auth_method: "oauth2",
    }),
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  await u.click(await view.findByRole("combobox", { name: METHOD }));
  expect(optionStarting("Pass-through (Onyx login)")).toBeInTheDocument();
});

test("a saved Onyx login stays a choice after another method is picked", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "graphql",
      auth_mode: "individual",
      auth_method: "onyx_login",
      oauth_client: null,
      config: GRAPHQL_CONFIG,
    }),
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  expect(await view.findByRole("combobox", { name: METHOD })).toHaveValue(
    "Pass-through (Onyx login)"
  );

  // A saved Onyx login stays a choice, so the admin can switch back to it.
  await chooseSignIn(u, view, "OAuth", "Organization");
  await u.click(view.getByRole("combobox", { name: METHOD }));
  expect(optionStarting("Pass-through")).toBeInTheDocument();
  await u.keyboard("{Escape}");
  expect(view.getByRole("tab", { name: "Organization" })).toHaveAttribute(
    "aria-selected",
    "true"
  );
});

/** Opens the server URL on the Overview for an edit and types a new one. */
async function typeServerUrl(
  u: ReturnType<typeof user>,
  view: ReturnType<typeof within>,
  url: string
) {
  await u.click(await view.findByRole("button", { name: copy.add.editUrl }));
  const field = view.getByRole("textbox", { name: copy.add.mcp.url.title });
  await u.clear(field);
  await u.type(field, url);
}

test("a new server URL saves on Enter once the check passes, with no Save button", async () => {
  const toastSuccess = jest.spyOn(toast, "success");
  mockProbe.mockResolvedValue(PUBLIC_PROBE);
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({ auth_mode: "none", auth_method: null }),
    [`PATCH ${URL_DETAIL}`]: makeDetail(),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open();
  const view = await inPanel();
  await typeServerUrl(u, view, "https://mcp.linear.app/v2");
  expect(
    view.queryByRole("button", { name: detailCopy.configuration.save })
  ).not.toBeInTheDocument();
  await u.keyboard("{Enter}");

  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toEqual({
      config: {
        shape: "mcp_server",
        server_url: "https://mcp.linear.app/v2",
        transport: "STREAMABLE_HTTP",
      },
    })
  );
  expect(mockProbe).toHaveBeenCalledWith(
    "https://mcp.linear.app/v2",
    expect.any(Function),
    expect.any(AbortSignal)
  );
  expect(toastSuccess).toHaveBeenCalledWith(detailCopy.overview.urlSaved);
  expect(
    await view.findByRole("button", { name: copy.add.editUrl })
  ).toBeInTheDocument();
});

test("the server URL pencil opens the field with the cursor at the end and nothing selected", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail(),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open();
  const view = await inPanel();
  await u.click(await view.findByRole("button", { name: copy.add.editUrl }));
  const field = view.getByRole("textbox", { name: copy.add.mcp.url.title });
  await waitFor(() => expect(field).toHaveFocus());
  const end = "https://mcp.linear.app/mcp".length;
  expect((field as HTMLInputElement).selectionStart).toBe(end);
  expect((field as HTMLInputElement).selectionEnd).toBe(end);
});

test("an unreachable server URL keeps the typed URL with the error, and Esc goes back to the saved one", async () => {
  mockProbe.mockResolvedValue({
    kind: "unreachable",
    reason: "connection_failed",
  });
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail(),
    "/api/admin/integrations": [],
  });
  const u = user();
  open();
  const view = await inPanel();
  await typeServerUrl(u, view, "https://down.example.com/mcp{Enter}");

  expect(await view.findByRole("alert")).toHaveTextContent(
    copy.add.mcp.probe.unreachable
  );
  const field = view.getByRole("textbox", { name: copy.add.mcp.url.title });
  expect(field).toHaveValue("https://down.example.com/mcp");
  expect(field).not.toHaveAttribute("readonly");
  expect(
    fetchMock.mock.calls.some(([, init]) => init?.method === "PATCH")
  ).toBe(false);

  await u.keyboard("{Escape}");
  expect(field).toHaveValue("https://mcp.linear.app/mcp");
  expect(view.getByRole("button", { name: copy.add.editUrl })).toBeVisible();
  expect(view.queryByRole("alert")).not.toBeInTheDocument();
});

test("a click away checks and saves a changed server URL, and closes an unchanged one", async () => {
  let finishProbe: (probe: typeof PUBLIC_PROBE) => void = () => undefined;
  mockProbe.mockImplementation(
    () =>
      new Promise((resolve) => {
        finishProbe = resolve;
      })
  );
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({ auth_mode: "none", auth_method: null }),
    [`PATCH ${URL_DETAIL}`]: makeDetail(),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open();
  const view = await inPanel();

  await u.click(await view.findByRole("button", { name: copy.add.editUrl }));
  await u.click(view.getByRole("region", { name: detailCopy.overview.facts }));
  expect(mockProbe).not.toHaveBeenCalled();
  expect(view.getByRole("button", { name: copy.add.editUrl })).toBeVisible();

  await typeServerUrl(u, view, "https://mcp.linear.app/v2");
  await u.click(view.getByRole("region", { name: detailCopy.overview.facts }));
  expect(mockProbe).toHaveBeenCalledTimes(1);
  // A second click away while the check runs does not stop it.
  await u.click(view.getByRole("region", { name: detailCopy.overview.facts }));
  await act(async () => finishProbe(PUBLIC_PROBE));

  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toMatchObject({
      config: { server_url: "https://mcp.linear.app/v2" },
    })
  );
});

test("each section's footer shows only with a change in that section", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail(),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const clientId = await view.findByRole("textbox", {
    name: copy.signIn.oauth.clientId,
  });
  const saveOf = (card: string) =>
    view.queryByRole("button", { name: `Save the ${card}` });
  expect(saveOf("sign-in")).not.toBeInTheDocument();
  expect(saveOf("advanced settings")).not.toBeInTheDocument();
  expect(
    view.queryByRole("button", { name: copy.add.cancel })
  ).not.toBeInTheDocument();

  await u.type(clientId, "-2");
  expect(saveOf("sign-in")).toBeEnabled();
  // A sign-in change is not an Advanced change.
  expect(saveOf("advanced settings")).not.toBeInTheDocument();
  await openAdvanced(u, view);
  await u.click(
    await view.findByRole("combobox", { name: copy.add.mcp.transport.title })
  );
  await u.click(
    screen.getByRole("option", { name: copy.add.mcp.transport.sse })
  );
  expect(saveOf("advanced settings")).toBeEnabled();

  // On the Overview, the description Save waits for a new text.
  await u.click(screen.getByRole("tab", { name: detailCopy.tabs.overview }));
  const overview = await inPanel();
  await u.click(
    overview.getByRole("button", { name: detailCopy.overview.editDescription })
  );
  const description = overview.getByRole("button", {
    name: "Save the description",
  });
  expect(description).toBeDisabled();
  await u.type(
    overview.getByRole("textbox", { name: copy.add.description.title }),
    "!"
  );
  expect(description).toBeEnabled();
});

test("a saved server URL in another form than Onyx writes shows no change on load", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({
      config: {
        shape: "mcp_server",
        server_url: "https://mcp.linear.app",
        transport: "STREAMABLE_HTTP",
        sends_chat_file_ids: false,
        catalog_key: null,
        products: [],
        uses_onyx_client: false,
      },
    }),
    [`PATCH ${URL_DETAIL}`]: makeDetail(),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  await openAdvanced(u, view);
  expect(
    view.queryByRole("button", { name: "Save the advanced settings" })
  ).not.toBeInTheDocument();
  // Configuration checked the saved server once; checking the same URL
  // again on the Overview is no change and no new check.
  await waitFor(() => expect(mockProbe).toHaveBeenCalledTimes(1));
  await typeServerUrl(
    u,
    within(overviewPanel()),
    "https://mcp.linear.app{Enter}"
  );
  expect(mockProbe).toHaveBeenCalledTimes(1);
  const unload = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(unload);
  expect(unload.defaultPrevented).toBe(false);

  // A transport change alone keeps the saved URL as it is.
  await u.click(
    await view.findByRole("combobox", { name: copy.add.mcp.transport.title })
  );
  await u.click(
    screen.getByRole("option", { name: copy.add.mcp.transport.sse })
  );
  await u.click(
    view.getByRole("button", { name: "Save the advanced settings" })
  );
  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toEqual({
      config: {
        shape: "mcp_server",
        server_url: "https://mcp.linear.app",
        transport: "SSE",
      },
    })
  );
});

test("a changed transport saves in the Advanced section, with no reconnect", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({
      auth_mode: "individual",
      auth_method: "oauth2",
    }),
    [`PATCH ${URL_DETAIL}`]: makeDetail(),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const advanced = await view.findByRole("region", { name: copy.add.advanced });
  await openAdvanced(u, view);
  expect(
    within(advanced).getByText(
      detailCopy.configuration.connection.transportNote
    )
  ).toBeInTheDocument();
  await u.click(
    await view.findByRole("combobox", { name: copy.add.mcp.transport.title })
  );
  await u.click(
    screen.getByRole("option", { name: copy.add.mcp.transport.sse })
  );
  await u.click(
    view.getByRole("button", { name: "Save the advanced settings" })
  );

  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toEqual({
      config: {
        shape: "mcp_server",
        server_url: "https://mcp.linear.app/mcp",
        transport: "SSE",
      },
    })
  );
  expect(screen.queryByText("Change the server URL?")).not.toBeInTheDocument();
});

test("a catalog integration offers no transport, and its own client shows the server's client authentication under Advanced", async () => {
  mockFetch({
    [URL_DETAIL]: googleDetail("own-id"),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
    "/api/integrations/catalog": [GOOGLE_ENTRY_PRODUCTS],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  expect(
    await view.findByRole("region", { name: copy.catalog.products.title })
  ).toBeInTheDocument();
  const advanced = view.getByRole("region", { name: copy.add.advanced });
  await openAdvanced(u, within(advanced));
  expect(
    within(advanced).getByRole("textbox", {
      name: copy.signIn.oauth.clientAuthentication.title,
    })
  ).toHaveValue("From the server");
  expect(
    within(advanced).queryByRole("combobox", {
      name: copy.add.mcp.transport.title,
    })
  ).not.toBeInTheDocument();
  // A catalog server is not checked on Configuration.
  expect(mockProbe).not.toHaveBeenCalled();
});

test("Configuration checks a custom MCP server once when the tab shows, and recommends what it found", async () => {
  mockProbe.mockResolvedValue({
    kind: "oauth",
    transport: "STREAMABLE_HTTP",
    discovery: {
      status: "metadata_found",
      supports_automatic_registration: false,
      supports_client_metadata: null,
      authorization_endpoint: "https://mcp.example.com/authorize",
      token_endpoint: "https://mcp.example.com/token",
      token_endpoint_auth_method: "client_secret_basic",
    },
  });
  mockFetch({
    [URL_DETAIL]: makeDetail(),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  // The Configuration tab is mounted on the Overview but hidden: no check.
  open();
  await (
    await inPanel()
  ).findByRole("button", {
    name: detailCopy.overview.editDescription,
  });
  expect(mockProbe).not.toHaveBeenCalled();

  await u.click(
    screen.getByRole("tab", { name: detailCopy.tabs.configuration })
  );
  const view = await inPanel();
  const section = await view.findByRole("region", { name: copy.signIn.title });
  await waitFor(() => expect(mockProbe).toHaveBeenCalledTimes(1));
  expect(mockProbe).toHaveBeenCalledWith(
    "https://mcp.linear.app/mcp",
    expect.any(Function),
    expect.any(AbortSignal)
  );
  const method = within(section)
    .getByRole("combobox", { name: copy.signIn.method.title })
    .closest(".opal-input");
  expect(
    await within(method as HTMLElement).findByText(copy.signIn.recommended)
  ).toBeVisible();

  // Typing, another tab and back check nothing again.
  await u.type(
    within(section).getByRole("textbox", { name: copy.signIn.oauth.clientId }),
    "-2"
  );
  await u.click(screen.getByRole("tab", { name: detailCopy.tabs.overview }));
  await u.click(
    screen.getByRole("tab", { name: detailCopy.tabs.configuration })
  );
  await u.click(
    within(section).getByRole("combobox", {
      name: copy.signIn.oauth.providerMode.title,
    })
  );
  expect(optionStarting("Enter client ID and secret")).toHaveTextContent(
    copy.signIn.recommended
  );
  expect(mockProbe).toHaveBeenCalledTimes(1);
});

test("a user who cannot manage the integration does not check its server", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({ can_manage: false }),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  open("configuration");
  const view = await inPanel();
  await view.findByRole("region", { name: copy.signIn.title });
  expect(mockProbe).not.toHaveBeenCalled();
});

test("Overview shows the server URL and description beside the facts, with Edit links to Configuration", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail(),
    [URL_ACTIONS]: NO_ACTIONS,
    [USERS]: [],
  });
  const u = user();
  open();
  const view = await inPanel();
  const details = await view.findByRole("region", {
    name: copy.add.details.title,
  });
  expect(
    within(details).getByRole("textbox", { name: copy.add.mcp.url.title })
  ).toHaveValue("https://mcp.linear.app/mcp");
  expect(within(details).getByText("Manage issues")).toBeInTheDocument();
  const facts = view.getByRole("region", { name: detailCopy.overview.facts });
  expect(within(facts).getByText("MCP server")).toBeInTheDocument();
  expect(
    within(facts).getByText("OAuth · each user signs in")
  ).toBeInTheDocument();
  expect(within(facts).getByText("admin@example.com")).toBeInTheDocument();
  // The transport is set on Configuration.
  expect(
    view.queryByText(copy.add.mcp.transport.title)
  ).not.toBeInTheDocument();

  await u.click(
    within(facts).getByRole("button", { name: detailCopy.overview.editSignIn })
  );
  expect(window.location.search).toBe("?tab=configuration");
  await waitFor(() =>
    expect(
      screen.getByRole("region", { name: copy.signIn.title })
    ).toHaveFocus()
  );
});

test("a new server URL asks first when each user must connect again, and Cancel keeps the saved one", async () => {
  // The check ends while findByText waits, so the confirmation opens
  // inside the wait.
  let finishProbe: (probe: typeof PUBLIC_PROBE) => void = () => undefined;
  mockProbe.mockImplementation(
    () =>
      new Promise((resolve) => {
        finishProbe = resolve;
      })
  );
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({
      auth_mode: "individual",
      auth_method: "oauth2",
    }),
    [`PATCH ${URL_DETAIL}`]: makeDetail(),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open();
  const view = await inPanel();
  await typeServerUrl(u, view, "https://mcp.linear.app/v2{Enter}");
  finishProbe(PUBLIC_PROBE);

  expect(await screen.findByText("Change the server URL?")).toBeInTheDocument();
  expect(
    screen.getByText(
      "Each user must connect Linear again before they can use it."
    )
  ).toBeInTheDocument();
  expect(() => requestBody(fetchMock, "PATCH", URL_DETAIL)).toThrow();
  await u.click(screen.getByRole("button", { name: "Cancel" }));
  await waitFor(() =>
    expect(screen.queryByText("Change the server URL?")).not.toBeInTheDocument()
  );
  expect(
    view.getByRole("textbox", { name: copy.add.mcp.url.title })
  ).toHaveValue("https://mcp.linear.app/mcp");
  expect(() => requestBody(fetchMock, "PATCH", URL_DETAIL)).toThrow();

  await typeServerUrl(u, view, "https://mcp.linear.app/v2{Enter}");
  finishProbe(PUBLIC_PROBE);
  await u.click(
    await screen.findByRole("button", { name: "Change Server URL" })
  );
  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toMatchObject({
      config: { shape: "mcp_server", server_url: "https://mcp.linear.app/v2" },
    })
  );
});

test("sends an edited endpoint line, or a reimported spec", async () => {
  const REIMPORTED = '{"openapi": "3.0.0", "components": {}}';
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "openapi",
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config: OPENAPI_VIEW,
    }),
    [`PATCH ${URL_DETAIL}`]: makeDetail(),
    "POST /api/integrations/openapi": {
      ...OPENAPI_VIEW,
      openapi_document: REIMPORTED,
    },
    "/api/admin/integrations": [],
  });
  const u = user();
  open();
  const view = await inPanel();
  const pathInput = await view.findByRole("textbox", {
    name: "Path for endpoint 1",
  });
  const nameInput = view.getByRole("textbox", {
    name: "Name for endpoint 1",
  });
  expect(pathInput).toHaveValue("/reports");
  expect(nameInput).toHaveValue("List reports");
  const save = () => view.getByRole("button", { name: "Save the endpoints" });

  await u.clear(nameInput);
  await u.type(nameInput, "List all reports");
  await u.type(
    view.getByRole("textbox", { name: copy.add.rest.baseUrl.title }),
    "/"
  );
  await u.click(save());
  await confirmSignInChange(u);
  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toMatchObject({
      config: {
        shape: "openapi",
        openapi_document: OPENAPI_VIEW.openapi_document,
        base_url: "https://reports.example.com",
        endpoints: ["GET /reports List all reports"],
      },
    })
  );

  // A reimport that changes only the document is still a change.
  await u.type(
    view.getByRole("textbox", { name: copy.add.rest.import.url }),
    "https://reports.example.com/openapi.json"
  );
  await u.click(
    view.getByRole("button", { name: copy.add.rest.import.submit })
  );
  await waitFor(() =>
    expect(
      view.getByRole("textbox", { name: "Name for endpoint 1" })
    ).toHaveValue("List reports")
  );
  await u.click(save());
  await confirmSignInChange(u);
  await waitFor(() =>
    expect(patchBodies(fetchMock).at(-1)).toMatchObject({
      config: {
        shape: "openapi",
        openapi_document: REIMPORTED,
        base_url: "https://reports.example.com",
        endpoints: ["GET /reports List reports"],
      },
    })
  );
});

test.each([
  // Against the URL that the admin entered.
  [
    "https://pets.example.com/api/v3/openapi.json",
    "/api/v3",
    undefined,
    "https://pets.example.com/api/v3",
  ],
  // Against the URL where Onyx found the spec, under it or after a redirect.
  [
    "https://pets.example.com/docs",
    "api",
    "https://pets.example.com/docs/v3/openapi.json",
    "https://pets.example.com/docs/v3/api",
  ],
])(
  "resolves a relative server of a spec imported from %s",
  async (specUrl, baseUrl, foundAt, resolved) => {
    const fetchMock = mockFetch({
      [URL_DETAIL]: makeDetail({
        kind: "api",
        shape: "openapi",
        auth_mode: "none",
        auth_method: null,
        oauth_client: null,
        config: OPENAPI_VIEW,
      }),
      [`PATCH ${URL_DETAIL}`]: makeDetail(),
      "POST /api/integrations/openapi": {
        ...OPENAPI_VIEW,
        base_url: baseUrl,
        spec_url: foundAt,
      },
      "/api/admin/integrations": [],
    });
    const u = user();
    open();
    const view = await inPanel();
    await u.type(
      await view.findByRole("textbox", { name: copy.add.rest.import.url }),
      specUrl
    );
    await u.click(
      view.getByRole("button", { name: copy.add.rest.import.submit })
    );
    await waitFor(() =>
      expect(
        view.getByRole("textbox", { name: copy.add.rest.baseUrl.title })
      ).toHaveValue(resolved)
    );
    await u.click(view.getByRole("button", { name: "Save the endpoints" }));
    await waitFor(() =>
      expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toMatchObject({
        config: { base_url: resolved },
      })
    );
  }
);

test("a server URL with a port variable and no default stays editable", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "openapi",
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config: OPENAPI_VIEW,
    }),
    "POST /api/integrations/openapi": {
      ...OPENAPI_VIEW,
      base_url: "https://api.example.com:{port}/v1",
    },
  });
  const u = user();
  open();
  const view = await inPanel();
  await u.type(
    await view.findByRole("textbox", { name: copy.add.rest.import.url }),
    "https://pets.example.com/openapi.json"
  );
  await u.click(
    view.getByRole("button", { name: copy.add.rest.import.submit })
  );

  await waitFor(() =>
    expect(
      view.getByRole("textbox", { name: copy.add.rest.baseUrl.title })
    ).toHaveValue("https://api.example.com:{port}/v1")
  );
});

test("a refused REST upload blocks Save until a spec imports", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "openapi",
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config: OPENAPI_VIEW,
    }),
    "POST /api/integrations/openapi": NEW_SPEC,
  });
  const big = new File(["x"], "openapi.json");
  Object.defineProperty(big, "size", { value: 5 * 1024 * 1024 + 1 });
  const u = user();
  open();
  const view = await inPanel();
  const input = await waitFor(() => {
    const found =
      activePanel().querySelector<HTMLInputElement>('input[type="file"]');
    if (!found) throw new Error("No file input");
    return found;
  });
  await u.upload(input, big);
  expect(await view.findByText(copy.add.api.tooLarge)).toBeInTheDocument();
  const save = () => view.queryByRole("button", { name: "Save the endpoints" });
  expect(save()).not.toBeInTheDocument();

  await u.type(
    view.getByRole("textbox", { name: copy.add.rest.import.url }),
    "https://pets.example.com/openapi.json"
  );
  await u.click(
    view.getByRole("button", { name: copy.add.rest.import.submit })
  );

  await waitFor(() =>
    expect(view.queryByText(copy.add.api.tooLarge)).not.toBeInTheDocument()
  );
  expect(save()).toBeEnabled();
});

test("Cancel during a REST import discards the import when it answers", async () => {
  const toastSuccess = jest.spyOn(toast, "success");
  let answerImport: () => void = () => undefined;
  mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "openapi",
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config: OPENAPI_VIEW,
    }),
    "POST /api/integrations/openapi": () =>
      new Promise((resolve) => {
        answerImport = () => resolve(NEW_SPEC);
      }),
  });
  const u = user();
  open();
  const view = await inPanel();
  await u.type(
    await view.findByRole("textbox", { name: copy.add.rest.baseUrl.title }),
    "/v2"
  );
  await u.type(
    view.getByRole("textbox", { name: copy.add.rest.import.url }),
    "https://pets.example.com/openapi.json"
  );
  await u.click(
    view.getByRole("button", { name: copy.add.rest.import.submit })
  );
  await u.click(view.getByRole("button", { name: copy.add.cancel }));
  await act(async () => answerImport());

  expect(
    view.queryByRole("button", { name: "Save the endpoints" })
  ).not.toBeInTheDocument();
  expect(toastSuccess).not.toHaveBeenCalled();
});

test("an import from before Cancel does not end a newer import", async () => {
  const answers: (() => void)[] = [];
  mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "openapi",
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config: OPENAPI_VIEW,
    }),
    "POST /api/integrations/openapi": () =>
      new Promise((resolve) => {
        answers.push(() => resolve(NEW_SPEC));
      }),
  });
  const u = user();
  open();
  const view = await inPanel();
  const startImport = async () => {
    await u.type(
      view.getByRole("textbox", { name: copy.add.rest.baseUrl.title }),
      "/v2"
    );
    await u.type(
      view.getByRole("textbox", { name: copy.add.rest.import.url }),
      "https://pets.example.com/openapi.json"
    );
    await u.click(
      view.getByRole("button", { name: copy.add.rest.import.submit })
    );
  };
  await view.findByRole("textbox", { name: copy.add.rest.baseUrl.title });
  await startImport();
  await u.click(view.getByRole("button", { name: copy.add.cancel }));
  await startImport();
  await act(async () => answers[0]?.());

  // The second import still runs, so Save waits for it.
  expect(
    view.getByRole("button", { name: "Save the endpoints" })
  ).toBeDisabled();
});

test("a refused REST upload can be discarded to keep the current spec", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "openapi",
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config: OPENAPI_VIEW,
    }),
  });
  const big = new File(["x"], "openapi.json");
  Object.defineProperty(big, "size", { value: 5 * 1024 * 1024 + 1 });
  const u = user();
  open();
  const view = await inPanel();
  await view.findByRole("region", { name: /^(Endpoints|Schema)$/ });
  const save = () => view.queryByRole("button", { name: "Save the endpoints" });
  await u.type(
    view.getByRole("textbox", { name: copy.add.rest.baseUrl.title }),
    "/v2"
  );
  expect(save()).toBeEnabled();
  const input =
    activePanel().querySelector<HTMLInputElement>('input[type="file"]');
  if (!input) throw new Error("No file input");
  await u.upload(input, big);
  expect(await view.findByText(copy.add.api.tooLarge)).toBeInTheDocument();
  expect(save()).toBeDisabled();

  await u.click(view.getByRole("button", { name: copy.add.api.upload.remove }));

  expect(view.queryByText(copy.add.api.tooLarge)).not.toBeInTheDocument();
  expect(save()).toBeEnabled();
});

test("discarding a refused REST upload keeps a later URL import error", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "openapi",
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config: OPENAPI_VIEW,
    }),
    "POST /api/integrations/openapi": new Response(
      JSON.stringify({ detail: "Could not fetch the spec" }),
      { status: 400 }
    ),
  });
  const big = new File(["x"], "openapi.json");
  Object.defineProperty(big, "size", { value: 5 * 1024 * 1024 + 1 });
  const u = user();
  open();
  const view = await inPanel();
  await view.findByRole("region", { name: /^(Endpoints|Schema)$/ });
  const save = () => view.queryByRole("button", { name: "Save the endpoints" });
  const input =
    activePanel().querySelector<HTMLInputElement>('input[type="file"]');
  if (!input) throw new Error("No file input");
  await u.upload(input, big);
  expect(await view.findByText(copy.add.api.tooLarge)).toBeInTheDocument();

  await u.type(
    view.getByRole("textbox", { name: copy.add.rest.import.url }),
    "https://pets.example.com/openapi.json"
  );
  await u.click(
    view.getByRole("button", { name: copy.add.rest.import.submit })
  );
  expect(await view.findByText("Could not fetch the spec")).toBeInTheDocument();

  const remove = view.queryByRole("button", {
    name: copy.add.api.upload.remove,
  });
  if (remove) await u.click(remove);
  expect(view.getByText("Could not fetch the spec")).toBeInTheDocument();
  expect(save()).not.toBeInTheDocument();
});

/** Makes the next file read fail, as an unreadable file does. */
function failNextRead(): void {
  jest
    .spyOn(FileReader.prototype, "readAsText")
    .mockImplementationOnce(function (this: FileReader) {
      setTimeout(() => this.dispatchEvent(new ProgressEvent("error")));
    });
}

test.each([
  ["a blank", false],
  ["an unreadable", true],
])(
  "%s REST upload blocks Save until it is discarded",
  async (_, unreadable) => {
    mockFetch({
      [URL_DETAIL]: makeDetail({
        kind: "api",
        shape: "openapi",
        auth_mode: "none",
        auth_method: null,
        oauth_client: null,
        config: OPENAPI_VIEW,
      }),
    });
    if (unreadable) failNextRead();
    const u = user();
    open();
    const view = await inPanel();
    await view.findByRole("region", { name: /^(Endpoints|Schema)$/ });
    const save = () =>
      view.queryByRole("button", { name: "Save the endpoints" });
    await u.type(
      view.getByRole("textbox", { name: copy.add.rest.baseUrl.title }),
      "/v2"
    );
    const input =
      activePanel().querySelector<HTMLInputElement>('input[type="file"]');
    if (!input) throw new Error("No file input");
    await u.upload(input, new File(unreadable ? ["{}"] : [], "openapi.json"));

    expect(
      await view.findByText(copy.add.rest.import.failed)
    ).toBeInTheDocument();
    expect(save()).toBeDisabled();

    await u.click(
      view.getByRole("button", { name: copy.add.api.upload.remove })
    );
    expect(
      view.queryByText(copy.add.rest.import.failed)
    ).not.toBeInTheDocument();
    expect(save()).toBeEnabled();
  }
);

test("a failed spec import blocks Save until the import is discarded", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "openapi",
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config: OPENAPI_VIEW,
    }),
    "POST /api/integrations/openapi": new Response(
      JSON.stringify({ detail: "Could not fetch the spec" }),
      { status: 400 }
    ),
  });
  const u = user();
  open();
  const view = await inPanel();
  await view.findByRole("region", { name: /^(Endpoints|Schema)$/ });
  const save = () => view.queryByRole("button", { name: "Save the endpoints" });
  const baseUrl = view.getByRole("textbox", {
    name: copy.add.rest.baseUrl.title,
  });
  await u.clear(baseUrl);
  await u.type(baseUrl, "https://new.example.com");
  expect(save()).toBeEnabled();

  const specUrl = view.getByRole("textbox", { name: copy.add.rest.import.url });
  await u.type(specUrl, "https://new.example.com/openapi.json");
  await u.click(
    view.getByRole("button", { name: copy.add.rest.import.submit })
  );

  expect(await view.findByText("Could not fetch the spec")).toBeInTheDocument();
  expect(save()).toBeDisabled();

  await u.clear(specUrl);
  expect(view.queryByText("Could not fetch the spec")).not.toBeInTheDocument();
  expect(save()).toBeEnabled();
});

test("keeps the Base URL when a spec imported from a URL has no single server", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "openapi",
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config: OPENAPI_VIEW,
    }),
    "POST /api/integrations/openapi": {
      ...OPENAPI_VIEW,
      endpoints: ["GET /pets List pets"],
      base_url: "",
    },
  });
  const u = user();
  open();
  const view = await inPanel();
  await view.findByRole("textbox", {
    name: "Path for endpoint 1",
  });
  await u.type(
    view.getByRole("textbox", { name: copy.add.rest.import.url }),
    "https://docs.example.com/openapi.json"
  );
  await u.click(
    view.getByRole("button", { name: copy.add.rest.import.submit })
  );

  await waitFor(() =>
    expect(
      view.getByRole("textbox", { name: "Path for endpoint 1" })
    ).toHaveValue("/pets")
  );
  expect(
    view.getByRole("textbox", { name: "Name for endpoint 1" })
  ).toHaveValue("List pets");
  expect(
    view.getByRole("textbox", { name: copy.add.rest.baseUrl.title })
  ).toHaveValue(OPENAPI_VIEW.base_url);
});

test("sends the stored lines unchanged when only the Base URL changes", async () => {
  // The backend keeps the operation of a line sent as shown, also one whose
  // line does not parse back to it.
  const config: OpenApiConfigView = {
    ...OPENAPI_VIEW,
    endpoints: ["GET /reports?search term List reports", "GET /ping "],
  };
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "openapi",
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config,
    }),
    [`PATCH ${URL_DETAIL}`]: makeDetail(),
    "/api/admin/integrations": [],
  });
  const u = user();
  open();
  const view = await inPanel();
  const baseUrl = await view.findByRole("textbox", {
    name: copy.add.rest.baseUrl.title,
  });
  await u.clear(baseUrl);
  await u.type(baseUrl, "https://staging.example.com");
  await u.click(view.getByRole("button", { name: "Save the endpoints" }));

  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toMatchObject({
      config: {
        shape: "openapi",
        openapi_document: config.openapi_document,
        base_url: "https://staging.example.com",
        endpoints: config.endpoints,
      },
    })
  );
});

test("Endpoints Cancel shows only with a change and restores the saved endpoints", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "openapi",
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config: OPENAPI_VIEW,
    }),
  });
  const u = user();
  open();
  const view = await inPanel();
  const baseUrl = await view.findByRole("textbox", {
    name: copy.add.rest.baseUrl.title,
  });
  expect(
    view.queryByRole("button", { name: copy.add.cancel })
  ).not.toBeInTheDocument();
  await u.clear(baseUrl);
  await u.type(baseUrl, "https://other.example.com");
  await u.click(view.getByRole("button", { name: copy.add.cancel }));

  expect(
    view.getByRole("textbox", { name: copy.add.rest.baseUrl.title })
  ).toHaveValue("https://reports.example.com");
  expect(
    view.queryByRole("button", { name: copy.add.cancel })
  ).not.toBeInTheDocument();
  expect(
    fetchMock.mock.calls.some(([, init]) => init?.method === "PATCH")
  ).toBe(false);
});

test("refuses a Base URL that is not a URL", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "openapi",
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config: OPENAPI_VIEW,
    }),
    [`PATCH ${URL_DETAIL}`]: makeDetail(),
  });
  const u = user();
  open();
  const view = await inPanel();
  const baseUrl = await view.findByRole("textbox", {
    name: copy.add.rest.baseUrl.title,
  });
  await u.clear(baseUrl);
  await u.type(baseUrl, "reports.example.com");
  await u.click(view.getByRole("button", { name: "Save the endpoints" }));

  expect(
    await view.findByText(copy.add.rest.baseUrl.required)
  ).toBeInTheDocument();
  expect(
    fetchMock.mock.calls.some(([, init]) => init?.method === "PATCH")
  ).toBe(false);
});

test("refuses blank endpoints", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "openapi",
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config: OPENAPI_VIEW,
    }),
    [`PATCH ${URL_DETAIL}`]: makeDetail(),
  });
  const u = user();
  open();
  const view = await inPanel();
  await u.click(await view.findByRole("button", { name: "Remove endpoint 1" }));
  await u.click(view.getByRole("button", { name: "Save the endpoints" }));

  expect(
    await view.findByText(copy.add.rest.endpoints.required)
  ).toBeInTheDocument();
  expect(
    fetchMock.mock.calls.some(([, init]) => init?.method === "PATCH")
  ).toBe(false);
});

test("saves a stored app with no endpoints", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "openapi",
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config: { ...OPENAPI_VIEW, endpoints: [] },
    }),
    [`PATCH ${URL_DETAIL}`]: makeDetail(),
    "/api/admin/integrations": [],
  });
  const u = user();
  open();
  const view = await inPanel();
  const baseUrl = await view.findByRole("textbox", {
    name: copy.add.rest.baseUrl.title,
  });
  await u.clear(baseUrl);
  await u.type(baseUrl, "https://staging.example.com");
  await u.click(view.getByRole("button", { name: "Save the endpoints" }));

  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toMatchObject({
      config: { base_url: "https://staging.example.com", endpoints: [""] },
    })
  );
  expect(
    view.queryByText(copy.add.rest.endpoints.required)
  ).not.toBeInTheDocument();
});

test("keeps the Base URL when an uploaded spec has a relative server", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "openapi",
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config: OPENAPI_VIEW,
    }),
    "POST /api/integrations/openapi": {
      ...OPENAPI_VIEW,
      endpoints: ["GET /pets List pets"],
      base_url: "/",
    },
  });
  const u = user();
  open();
  const view = await inPanel();
  await view.findByRole("textbox", {
    name: "Path for endpoint 1",
  });
  const input =
    activePanel().querySelector<HTMLInputElement>('input[type="file"]');
  if (!input) throw new Error("No file input");
  await u.upload(input, new File(['{"openapi": "3.0.0"}'], "openapi.json"));

  await waitFor(() =>
    expect(
      view.getByRole("textbox", { name: "Path for endpoint 1" })
    ).toHaveValue("/pets")
  );
  expect(
    view.getByRole("textbox", { name: "Name for endpoint 1" })
  ).toHaveValue("List pets");
  expect(
    view.getByRole("textbox", { name: copy.add.rest.baseUrl.title })
  ).toHaveValue(OPENAPI_VIEW.base_url);
});

test("a reimported spec with no endpoints keeps the current ones", async () => {
  const skipped = "POST /reports: the request body is not JSON";
  mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "openapi",
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config: OPENAPI_VIEW,
    }),
    "POST /api/integrations/openapi": {
      ...OPENAPI_VIEW,
      openapi_document: '{"openapi": "3.0.0", "paths": {}}',
      endpoints: [],
      skipped: [skipped],
    },
  });
  const u = user();
  open();
  const view = await inPanel();
  await u.type(
    await view.findByRole("textbox", { name: copy.add.rest.import.url }),
    "https://reports.example.com/openapi.json"
  );
  await u.click(
    view.getByRole("button", { name: copy.add.rest.import.submit })
  );

  expect(
    await view.findByText(copy.add.rest.import.noActions)
  ).toBeInTheDocument();
  expect(
    view.getByRole("textbox", { name: "Path for endpoint 1" })
  ).toHaveValue("/reports");
  expect(
    view.getByRole("textbox", { name: "Name for endpoint 1" })
  ).toHaveValue("List reports");
  expect(
    view.queryByRole("button", { name: "Save the endpoints" })
  ).not.toBeInTheDocument();
});

test("lists the operations that a reimported spec skipped", async () => {
  const skipped = "POST /reports: the request body is not JSON";
  mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "openapi",
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config: OPENAPI_VIEW,
    }),
    "POST /api/integrations/openapi": {
      ...OPENAPI_VIEW,
      skipped: [skipped],
    },
  });
  const u = user();
  open();
  const view = await inPanel();
  await u.type(
    await view.findByRole("textbox", { name: copy.add.rest.import.url }),
    "https://reports.example.com/openapi.json"
  );
  await u.click(
    view.getByRole("button", { name: copy.add.rest.import.submit })
  );
  await u.click(
    await view.findByRole("button", {
      name: `Expand ${copy.add.detected.skippedTitle}`,
    })
  );
  expect(await view.findByText("/reports")).toBeVisible();
  expect(view.getByText("the request body is not JSON")).toBeVisible();
});

const GRAPHQL_CONFIG: GraphQLConfig = {
  shape: "graphql",
  endpoint_url: "https://api.example.com/graphql",
  graphql_schema: "type Query { a: Int }",
};

test.each<[IntegrationConfigView, string]>([
  [OPENAPI_VIEW, "openapi.json"],
  [GRAPHQL_CONFIG, "schema.graphql"],
])(
  "does not read an upload over the size limit (%#)",
  async (config, fileName) => {
    mockFetch({
      [URL_DETAIL]: makeDetail({
        kind: "api",
        shape: config.shape,
        auth_mode: "none",
        auth_method: null,
        oauth_client: null,
        config,
      }),
    });
    const readAsText = jest.spyOn(FileReader.prototype, "readAsText");
    const big = new File(["x"], fileName);
    Object.defineProperty(big, "size", { value: 5 * 1024 * 1024 + 1 });
    const u = user();
    open();
    const view = await inPanel();
    await view.findByRole("region", { name: /^(Endpoints|Schema)$/ });
    const input =
      activePanel().querySelector<HTMLInputElement>('input[type="file"]');
    if (!input) throw new Error("No file input");
    await u.upload(input, big);

    expect(await view.findByText(copy.add.api.tooLarge)).toBeInTheDocument();
    expect(readAsText).not.toHaveBeenCalled();
  }
);

test("blocks Save after a refused schema upload until the schema fits", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "graphql",
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config: GRAPHQL_CONFIG,
    }),
  });
  const big = new File(["x"], "schema.graphql");
  Object.defineProperty(big, "size", { value: 5 * 1024 * 1024 + 1 });
  const u = user();
  open();
  const view = await inPanel();
  await view.findByRole("region", { name: /^(Endpoints|Schema)$/ });
  const save = () => view.queryByRole("button", { name: "Save the endpoints" });
  const input =
    activePanel().querySelector<HTMLInputElement>('input[type="file"]');
  if (!input) throw new Error("No file input");
  await u.upload(input, big);

  expect(await view.findByText(copy.add.api.tooLarge)).toBeInTheDocument();
  expect(save()).not.toBeInTheDocument();

  await u.type(
    view.getByRole("textbox", { name: copy.add.graphql.schema.title }),
    " "
  );
  await waitFor(() => expect(save()).toBeEnabled());
});

test("a refused schema upload can be discarded to keep the current schema", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "graphql",
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config: GRAPHQL_CONFIG,
    }),
  });
  const big = new File(["x"], "schema.graphql");
  Object.defineProperty(big, "size", { value: 5 * 1024 * 1024 + 1 });
  const u = user();
  open();
  const view = await inPanel();
  await view.findByRole("region", { name: /^(Endpoints|Schema)$/ });
  const save = () => view.queryByRole("button", { name: "Save the endpoints" });
  const input =
    activePanel().querySelector<HTMLInputElement>('input[type="file"]');
  if (!input) throw new Error("No file input");
  await u.type(
    view.getByRole("textbox", { name: copy.add.graphql.endpointUrl.title }),
    "/v2"
  );
  await u.upload(input, big);
  expect(await view.findByText(copy.add.api.tooLarge)).toBeInTheDocument();
  expect(save()).toBeDisabled();

  await u.click(view.getByRole("button", { name: copy.add.api.upload.remove }));

  expect(view.queryByText(copy.add.api.tooLarge)).not.toBeInTheDocument();
  expect(save()).toBeEnabled();
  expect(
    view.getByRole("textbox", { name: copy.add.graphql.schema.title })
  ).toHaveValue(GRAPHQL_CONFIG.graphql_schema);
});

test("a blank schema upload blocks Save until it is cleared", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "graphql",
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config: GRAPHQL_CONFIG,
    }),
  });
  const u = user();
  open();
  const view = await inPanel();
  await view.findByRole("region", { name: /^(Endpoints|Schema)$/ });
  const save = () => view.queryByRole("button", { name: "Save the endpoints" });
  const input =
    activePanel().querySelector<HTMLInputElement>('input[type="file"]');
  if (!input) throw new Error("No file input");
  await u.type(
    view.getByRole("textbox", { name: copy.add.graphql.endpointUrl.title }),
    "/v2"
  );
  await u.upload(input, new File([], "schema.graphql"));

  expect(
    await view.findByText(copy.add.graphql.schema.required)
  ).toBeInTheDocument();
  expect(save()).toBeDisabled();

  await u.click(view.getByRole("button", { name: "Clear file" }));
  await waitFor(() => expect(save()).toBeEnabled());
  expect(
    view.getByRole("textbox", { name: copy.add.graphql.schema.title })
  ).toHaveValue(GRAPHQL_CONFIG.graphql_schema);
});

test("an unreadable schema upload blocks Save until it is removed", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "graphql",
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config: GRAPHQL_CONFIG,
    }),
  });
  failNextRead();
  const u = user();
  open();
  const view = await inPanel();
  await view.findByRole("region", { name: /^(Endpoints|Schema)$/ });
  const save = () => view.queryByRole("button", { name: "Save the endpoints" });
  const input =
    activePanel().querySelector<HTMLInputElement>('input[type="file"]');
  if (!input) throw new Error("No file input");
  await u.upload(input, new File(["type Query { a: Int }"], "schema.graphql"));

  expect(
    await view.findByText(copy.add.graphql.schema.required)
  ).toBeInTheDocument();
  expect(save()).not.toBeInTheDocument();

  await u.type(
    view.getByRole("textbox", { name: copy.add.graphql.endpointUrl.title }),
    "/v2"
  );
  expect(view.getByText(copy.add.graphql.schema.required)).toBeInTheDocument();
  expect(save()).toBeDisabled();

  await u.click(view.getByRole("button", { name: copy.add.api.upload.remove }));
  expect(
    view.queryByText(copy.add.graphql.schema.required)
  ).not.toBeInTheDocument();
  expect(save()).toBeEnabled();
  expect(
    view.getByRole("textbox", { name: copy.add.graphql.schema.title })
  ).toHaveValue(GRAPHQL_CONFIG.graphql_schema);
});

test("a schema loaded from the endpoint clears a refused upload", async () => {
  const loaded = "type Query { b: Int }";
  mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "graphql",
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config: GRAPHQL_CONFIG,
    }),
    "POST /api/integrations/graphql": {
      ...GRAPHQL_CONFIG,
      graphql_schema: loaded,
    },
  });
  const big = new File(["x"], "schema.graphql");
  Object.defineProperty(big, "size", { value: 5 * 1024 * 1024 + 1 });
  const u = user();
  open();
  const view = await inPanel();
  await view.findByRole("region", { name: /^(Endpoints|Schema)$/ });
  const save = () => view.queryByRole("button", { name: "Save the endpoints" });
  const input =
    activePanel().querySelector<HTMLInputElement>('input[type="file"]');
  if (!input) throw new Error("No file input");
  await u.upload(input, big);
  expect(await view.findByText(copy.add.api.tooLarge)).toBeInTheDocument();

  await u.click(
    view.getByRole("button", { name: copy.add.graphql.introspect.submit })
  );

  await waitFor(() =>
    expect(
      view.getByRole("textbox", { name: copy.add.graphql.schema.title })
    ).toHaveValue(loaded)
  );
  expect(view.queryByText(copy.add.api.tooLarge)).not.toBeInTheDocument();
  expect(save()).toBeEnabled();
});

test("a failed schema load blocks Save until the endpoint URL changes", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "graphql",
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config: GRAPHQL_CONFIG,
    }),
    "POST /api/integrations/graphql": new Response(
      JSON.stringify({ detail: "Could not load the schema" }),
      { status: 400 }
    ),
  });
  const u = user();
  open();
  const view = await inPanel();
  await view.findByRole("region", { name: /^(Endpoints|Schema)$/ });
  const save = () => view.queryByRole("button", { name: "Save the endpoints" });
  const endpoint = view.getByRole("textbox", {
    name: copy.add.graphql.endpointUrl.title,
  });
  await u.clear(endpoint);
  await u.type(endpoint, "https://new.example.com/graphql");
  await u.click(
    view.getByRole("button", { name: copy.add.graphql.introspect.submit })
  );

  expect(
    await view.findByText("Could not load the schema")
  ).toBeInTheDocument();
  expect(save()).toBeDisabled();

  await u.type(endpoint, "2");
  expect(view.queryByText("Could not load the schema")).not.toBeInTheDocument();
  expect(save()).toBeEnabled();
  expect(
    view.getByRole("textbox", { name: copy.add.graphql.schema.title })
  ).toHaveValue(GRAPHQL_CONFIG.graphql_schema);
});

// Two UTF-8 bytes per character: over 5 MB in bytes, under it in characters.
const OVERSIZED_TEXT = "é".repeat(2.5 * 1024 * 1024 + 1);

test.each<[IntegrationConfigView, () => string]>([
  [OPENAPI_VIEW, () => copy.add.rest.import.upload],
  [GRAPHQL_CONFIG, () => copy.add.graphql.schema.upload],
  [GRAPHQL_CONFIG, () => copy.add.graphql.schema.title],
])("refuses pasted text over the size limit (%#)", async (config, target) => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: config.shape,
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config,
    }),
    [URL_ACTIONS]: NO_ACTIONS,
  });
  const u = user();
  open();
  const view = await inPanel();
  await view.findByRole("region", { name: /^(Endpoints|Schema)$/ });
  const control =
    view.queryByRole("button", { name: target() }) ??
    view.getByRole("textbox", { name: target() });
  await u.click(control);
  await u.paste(OVERSIZED_TEXT);

  expect(await view.findByText(copy.add.api.tooLarge)).toBeInTheDocument();
  if (config.shape === "graphql") {
    expect(
      view.getByRole("textbox", { name: copy.add.graphql.schema.title })
    ).toHaveValue(GRAPHQL_CONFIG.graphql_schema);
  }
  expect(
    fetchMock.mock.calls.some(([input]) =>
      String(input).includes("/integrations/openapi")
    )
  ).toBe(false);
});

test("blocks Save while a spec import runs", async () => {
  let finishImport: (view: OpenApiConfigView) => void = () => undefined;
  mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "openapi",
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config: OPENAPI_VIEW,
    }),
    "POST /api/integrations/openapi": () =>
      new Promise<OpenApiConfigView>((resolve) => {
        finishImport = resolve;
      }),
  });
  const u = user();
  open();
  const view = await inPanel();
  await view.findByRole("region", { name: /^(Endpoints|Schema)$/ });
  const save = () => view.queryByRole("button", { name: "Save the endpoints" });
  await u.type(
    view.getByRole("textbox", { name: copy.add.rest.baseUrl.title }),
    "/v2"
  );
  expect(save()).toBeEnabled();
  await u.type(
    view.getByRole("textbox", { name: copy.add.rest.import.url }),
    "https://reports.example.com/openapi.json"
  );
  await u.click(
    view.getByRole("button", { name: copy.add.rest.import.submit })
  );
  await waitFor(() => expect(save()).toBeDisabled());

  finishImport(NEW_SPEC);
  await waitFor(() => expect(save()).toBeEnabled());
});

test("blocks Save while a schema file is read", async () => {
  let finishRead: () => void = () => undefined;
  jest
    .spyOn(FileReader.prototype, "readAsText")
    .mockImplementation(function (this: FileReader) {
      finishRead = () => {
        Object.defineProperty(this, "result", {
          value: "type Query { b: Int }",
        });
        this.onload?.(new ProgressEvent("load") as ProgressEvent<FileReader>);
      };
    });
  mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "graphql",
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      config: GRAPHQL_CONFIG,
    }),
  });
  const u = user();
  open();
  const view = await inPanel();
  await view.findByRole("region", { name: /^(Endpoints|Schema)$/ });
  const save = () => view.queryByRole("button", { name: "Save the endpoints" });
  await u.type(
    view.getByRole("textbox", { name: copy.add.graphql.endpointUrl.title }),
    "/v2"
  );
  expect(save()).toBeEnabled();
  const input =
    activePanel().querySelector<HTMLInputElement>('input[type="file"]');
  if (!input) throw new Error("No file input");
  await u.upload(input, new File(["ignored"], "schema.graphql"));
  await waitFor(() => expect(save()).toBeDisabled());

  act(() => finishRead());
  await waitFor(() => expect(save()).toBeEnabled());
  expect(
    view.getByRole("textbox", { name: copy.add.graphql.schema.title })
  ).toHaveValue("type Query { b: Int }");
});

const KEY_SIGN_IN = {
  auth_method: "api_key" as const,
  oauth_client: null,
  header_template: { Authorization: "Bearer {api_key}" },
  credential_fields: [{ key: "api_key", label: "API Key", secret: true }],
};

test("an organization key that is not connected is the key field, with Save under it only after typing", async () => {
  const shared = makeDetail({
    ...KEY_SIGN_IN,
    auth_mode: "shared",
    organization_status: {
      state: "not_set_up",
      reason: null,
      uses_organization_connection: false,
    },
    setup_reason: "organization_not_connected",
  });
  const fetchMock = mockFetch({
    [URL_DETAIL]: shared,
    [`PATCH ${URL_DETAIL}`]: shared,
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const section = view.getByRole("region", { name: copy.signIn.title });
  const key = await within(section).findByLabelText("API Key");
  expect(within(section).queryByText("Not connected")).not.toBeInTheDocument();
  expect(
    within(section).queryByText("Connect the organization account.")
  ).not.toBeInTheDocument();
  expect(
    within(section).queryByRole("group", {
      name: detailCopy.configuration.organization.title,
    })
  ).not.toBeInTheDocument();
  expect(
    within(section).queryByRole("button", {
      name: detailCopy.configuration.organization.connect,
    })
  ).not.toBeInTheDocument();
  expect(
    within(section).queryByRole("button", { name: "Save the sign-in" })
  ).not.toBeInTheDocument();

  await u.type(key, "secret-1");
  await u.click(
    within(section).getByRole("button", { name: "Save the sign-in" })
  );

  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toEqual({
      organization_fields: { api_key: "secret-1" },
    })
  );
});

test("an organization key asks for each saved credential field while the header stays", async () => {
  const shared = makeDetail({
    ...KEY_SIGN_IN,
    credential_fields: [
      { key: "api_key", label: "API Key", secret: true },
      { key: "region", label: "Region", secret: false },
    ],
    auth_mode: "shared",
    organization_status: {
      state: "not_set_up",
      reason: null,
      uses_organization_connection: false,
    },
    setup_reason: "organization_not_connected",
  });
  const fetchMock = mockFetch({
    [URL_DETAIL]: shared,
    [`PATCH ${URL_DETAIL}`]: shared,
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const section = view.getByRole("region", { name: copy.signIn.title });
  await u.type(await within(section).findByLabelText("API Key"), "secret-1");
  await u.type(within(section).getByLabelText("Region"), "eu");
  await u.click(
    within(section).getByRole("button", { name: "Save the sign-in" })
  );

  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toEqual({
      organization_fields: { api_key: "secret-1", region: "eu" },
    })
  );
});

test("a switch to an organization key asks for the header's placeholders, which the save sets as the fields", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({
      ...KEY_SIGN_IN,
      credential_fields: [
        { key: "api_key", label: "API Key", secret: true },
        { key: "region", label: "Region", secret: false },
      ],
      auth_mode: "individual",
    }),
    [`PATCH ${URL_DETAIL}`]: makeDetail({
      ...KEY_SIGN_IN,
      auth_mode: "shared",
    }),
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  await u.click(await view.findByRole("tab", { name: "Organization" }));
  await u.type(view.getByLabelText("API Key"), "secret-1");
  expect(view.queryByLabelText("Region")).not.toBeInTheDocument();
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);

  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toMatchObject({
      auth_mode: "shared",
      organization_fields: { api_key: "secret-1" },
    })
  );
});

test("a switch of an API key to Organization shows the key field at once and saves the key with the sign-in", async () => {
  let current = makeDetail({ ...KEY_SIGN_IN, auth_mode: "individual" });
  const fetchMock = mockFetch({
    [URL_DETAIL]: () => current,
    [`PATCH ${URL_DETAIL}`]: () => {
      current = {
        ...current,
        auth_mode: "shared",
        organization_status: {
          state: "not_set_up",
          reason: null,
          uses_organization_connection: false,
        },
        setup_reason: "organization_not_connected",
      };
      return current;
    },
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  await view.findByRole("tab", { name: "Each User" });
  expect(view.queryByLabelText("API Key")).not.toBeInTheDocument();

  await u.click(view.getByRole("tab", { name: "Organization" }));
  const key = view.getByLabelText("API Key");
  await u.type(key, "secret-1");
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);

  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toMatchObject({
      auth_mode: "shared",
      auth_method: "api_key",
      organization_fields: { api_key: "secret-1" },
    })
  );
  const writes = fetchMock.mock.calls.filter(
    ([, init]) => init?.method && init.method !== "GET"
  );
  expect(writes).toHaveLength(1);
});

test("a refused key on a switch to Organization saves nothing and shows the reason under the key field", async () => {
  const toastError = jest.spyOn(toast, "error");
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({ ...KEY_SIGN_IN, auth_mode: "individual" }),
    [`PATCH ${URL_DETAIL}`]: new Response(
      JSON.stringify({
        detail: "Linear refused the key. Check it and try again.",
        error_code: "CREDENTIAL_INVALID",
      }),
      { status: 400 }
    ),
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  await u.click(await view.findByRole("tab", { name: "Organization" }));
  await u.type(view.getByLabelText("API Key"), "wrong");
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);

  expect(await view.findByText(copy.signIn.keyRefused)).toBeInTheDocument();
  expect(toastError).not.toHaveBeenCalled();
  const writes = fetchMock.mock.calls.filter(
    ([, init]) => init?.method && init.method !== "GET"
  );
  expect(writes).toHaveLength(1);
  // The switch stays a draft: nothing was saved.
  expect(view.getByRole("tab", { name: "Organization" })).toHaveAttribute(
    "aria-selected",
    "true"
  );
  expect(view.getByLabelText("API Key")).toHaveValue("wrong");
  expect(
    view.getByRole("button", { name: "Save the sign-in" })
  ).toBeInTheDocument();
});

test("a switch to Organization asks for the key before it saves", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({ ...KEY_SIGN_IN, auth_mode: "individual" }),
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  await u.click(await view.findByRole("tab", { name: "Organization" }));
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));

  expect(await view.findByText(copy.signIn.keyRequired)).toBeInTheDocument();
  expect(
    fetchMock.mock.calls.some(([, init]) => init?.method === "PATCH")
  ).toBe(false);
});

test.each([
  ["an API key for each user", { ...KEY_SIGN_IN, auth_mode: "individual" }],
  ["an organization key", { ...KEY_SIGN_IN, auth_mode: "shared" }],
] as const)(
  "with %s saved, the check of the server does not say that the server needs sign-in",
  async (_label, signIn) => {
    mockProbe.mockResolvedValue({ kind: "auth_unknown", transport: null });
    mockFetch({
      [URL_DETAIL]: makeDetail({ can_manage: true, ...signIn }),
      "/api/admin/integrations": [],
    });
    open("configuration");
    const view = await inPanel();
    await waitFor(() => expect(mockProbe).toHaveBeenCalled());
    await view.findByRole("combobox", { name: METHOD });

    expect(
      view.queryByText(copy.add.mcp.probe.authUnknown)
    ).not.toBeInTheDocument();
  }
);

test("a switch of the draft to No sign-in brings back the notice that the server needs sign-in", async () => {
  mockProbe.mockResolvedValue({ kind: "auth_unknown", transport: null });
  mockFetch({
    [URL_DETAIL]: makeDetail({
      can_manage: true,
      ...KEY_SIGN_IN,
      auth_mode: "individual",
    }),
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  await waitFor(() => expect(mockProbe).toHaveBeenCalled());
  await view.findByRole("combobox", { name: METHOD });
  expect(
    view.queryByText(copy.add.mcp.probe.authUnknown)
  ).not.toBeInTheDocument();

  await chooseSignIn(u, view, "No sign-in");

  expect(
    await view.findByText(copy.add.mcp.probe.authUnknown)
  ).toBeInTheDocument();
});

test("with no sign-in saved, the check of the server says that the server needs sign-in", async () => {
  mockProbe.mockResolvedValue({ kind: "auth_unknown", transport: null });
  mockFetch({
    [URL_DETAIL]: makeDetail({
      can_manage: true,
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
    }),
    "/api/admin/integrations": [],
  });
  open("configuration");
  const view = await inPanel();

  expect(
    await view.findByText(copy.add.mcp.probe.authUnknown)
  ).toBeInTheDocument();
});

test("Custom header template on Configuration shows the header fields", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({
      auth_mode: "shared",
      auth_method: "api_key",
      oauth_client: null,
      header_template: { Authorization: "Bearer {api_key}" },
      credential_fields: [{ key: "api_key", label: "API Key", secret: true }],
    }),
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  await u.click(
    await view.findByRole("combobox", { name: copy.signIn.sendAsTitle })
  );
  await u.click(
    await screen.findByRole("option", { name: "Custom header template" })
  );

  expect(
    view.getByRole("combobox", { name: copy.signIn.sendAsTitle })
  ).toHaveValue("Custom header template");
  expect(
    view.getByRole("textbox", { name: copy.signIn.header.value.title })
  ).toHaveValue("Bearer {api_key}");
});

test("a new header saves the typed organization key with it", async () => {
  const shared = makeDetail({
    auth_mode: "shared",
    auth_method: "api_key",
    oauth_client: null,
    header_template: { Authorization: "Bearer {api_key}" },
    credential_fields: [{ key: "api_key", label: "API Key", secret: true }],
    organization_status: {
      state: "not_set_up",
      reason: null,
      uses_organization_connection: true,
    },
    setup_reason: "organization_not_connected",
  });
  const fetchMock = mockFetch({
    [URL_DETAIL]: shared,
    [`PATCH ${URL_DETAIL}`]: {
      ...shared,
      header_template: { "X-Api-Key": "{api_key}" },
    },
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  await u.type(await view.findByLabelText("API Key"), "secret-1");
  await u.click(view.getByRole("combobox", { name: copy.signIn.sendAsTitle }));
  await u.click(await screen.findByRole("option", { name: "Custom header" }));
  await u.type(
    view.getByRole("textbox", { name: copy.signIn.header.name.title }),
    "X-Api-Key"
  );
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);

  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toMatchObject({
      header_template: { "X-Api-Key": "{api_key}" },
      organization_fields: { api_key: "secret-1" },
    })
  );
});

test("a server that another admin saved replaces the unsaved connection and organization key", async () => {
  const withServer = (server_url: string) =>
    makeDetail({
      auth_mode: "shared",
      auth_method: "api_key",
      oauth_client: null,
      header_template: { Authorization: "Bearer {api_key}" },
      credential_fields: [{ key: "api_key", label: "API Key", secret: true }],
      config: {
        shape: "mcp_server",
        server_url,
        transport: "STREAMABLE_HTTP",
        sends_chat_file_ids: false,
        catalog_key: null,
        products: [],
        uses_onyx_client: false,
      },
    });
  let current = withServer("https://a.example.com/mcp");
  mockFetch({
    [URL_DETAIL]: () => current,
    [`PATCH ${URL_DETAIL}`]: () => current,
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  await u.type(await (await inPanel()).findByLabelText("API Key"), "secret-1");
  // Another admin moves the integration to another server.
  current = withServer("https://b.example.com/mcp");
  await saveDescription(u, "Track issues");

  await waitFor(() =>
    expect(
      within(overviewPanel()).getByRole("textbox", {
        name: copy.add.mcp.url.title,
      })
    ).toHaveValue("https://b.example.com/mcp")
  );
  expect((await inPanel()).getByLabelText("API Key")).toHaveValue("");
});

test("a new Machine to Machine sign-in saves with the Advanced scopes", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
    }),
    [`PATCH ${URL_DETAIL}`]: makeDetail(),
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  await chooseSignIn(u, view, "OAuth", "Machine to Machine");
  await u.type(
    view.getByRole("textbox", { name: copy.signIn.oauth.tokenUrl }),
    "https://auth.example.com/token"
  );
  await u.type(
    view.getByRole("textbox", { name: copy.signIn.oauth.clientId }),
    "client-2"
  );
  await u.type(view.getByLabelText(copy.signIn.oauth.clientSecret), "secret-2");
  await openAdvanced(u, view);
  await u.type(
    view.getByRole("textbox", { name: copy.signIn.oauth.scopes.title }),
    "mcp:tools"
  );
  // The scopes of the new client save with it.
  expect(
    view.queryByRole("button", { name: "Save the advanced settings" })
  ).not.toBeInTheDocument();
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);

  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toMatchObject({
      auth_method: "client_credentials",
      oauth_client: { scopes: ["mcp:tools"] },
    })
  );
});

test("a new Machine to Machine client ID saves with the Advanced scopes", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({
      auth_mode: "shared",
      auth_method: "client_credentials",
      oauth_client: {
        provider_mode: "manual",
        authorization_url: "",
        token_url: "https://auth.example.com/token",
        scopes: ["mcp:tools"],
        additional_params: null,
        pkce: null,
        token_endpoint_auth_method: null,
        client_id: "client-1",
        client_secret: "abcd...wxyz",
      },
      header_template: null,
      credential_fields: [],
      organization_status: {
        state: "connected",
        reason: null,
        uses_organization_connection: false,
      },
    }),
    [`PATCH ${URL_DETAIL}`]: makeDetail(),
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const clientId = await view.findByRole("textbox", {
    name: copy.signIn.oauth.clientId,
  });
  await u.clear(clientId);
  await u.type(clientId, "client-2");
  await openAdvanced(u, view);
  const scopes = view.getByRole("textbox", {
    name: copy.signIn.oauth.scopes.title,
  });
  await u.clear(scopes);
  await u.type(scopes, "mcp:admin");
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);

  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toMatchObject({
      oauth_client: { client_id: "client-2", scopes: ["mcp:admin"] },
    })
  );
});

test("a transport save keeps the Advanced scopes of a new client for the sign-in save", async () => {
  const detail = makeDetail({
    auth_mode: "shared",
    auth_method: "client_credentials",
    oauth_client: {
      provider_mode: "manual",
      authorization_url: "",
      token_url: "https://auth.example.com/token",
      scopes: ["mcp:tools"],
      additional_params: null,
      pkce: null,
      token_endpoint_auth_method: null,
      client_id: "client-1",
      client_secret: "abcd...wxyz",
    },
    header_template: null,
    credential_fields: [],
    organization_status: {
      state: "connected",
      reason: null,
      uses_organization_connection: false,
    },
  });
  const fetchMock = mockFetch({
    [URL_DETAIL]: detail,
    [`PATCH ${URL_DETAIL}`]: detail,
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const clientId = await view.findByRole("textbox", {
    name: copy.signIn.oauth.clientId,
  });
  await u.clear(clientId);
  await u.type(clientId, "client-2");
  await openAdvanced(u, view);
  const scopes = view.getByRole("textbox", {
    name: copy.signIn.oauth.scopes.title,
  });
  await u.clear(scopes);
  await u.type(scopes, "mcp:admin");
  await u.click(
    view.getByRole("combobox", { name: copy.add.mcp.transport.title })
  );
  await u.click(
    screen.getByRole("option", { name: copy.add.mcp.transport.sse })
  );
  await u.click(
    view.getByRole("button", { name: "Save the advanced settings" })
  );
  const patches = () =>
    fetchMock.mock.calls
      .filter(
        ([input, init]) =>
          String(input) === URL_DETAIL && init?.method === "PATCH"
      )
      .map(([, init]) => JSON.parse(String(init?.body)));
  await waitFor(() => expect(patches()).toHaveLength(1));
  expect(patches()[0]).not.toHaveProperty("oauth_client");

  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);

  await waitFor(() => expect(patches()).toHaveLength(2));
  expect(patches()[1]).toMatchObject({
    oauth_client: { client_id: "client-2", scopes: ["mcp:admin"] },
  });
});

test("client credentials get a new organization token and cannot disconnect", async () => {
  const shared = makeDetail({
    auth_mode: "shared",
    auth_method: "client_credentials",
    oauth_client: {
      provider_mode: "manual",
      authorization_url: "",
      token_url: "https://auth.example.com/oauth/v1/token",
      scopes: ["mcp:tools"],
      additional_params: null,
      pkce: null,
      token_endpoint_auth_method: null,
      client_id: "client-1",
      client_secret: "abcd...wxyz",
    },
    header_template: null,
    credential_fields: [],
    organization_status: {
      state: "connected",
      reason: null,
      uses_organization_connection: false,
    },
  });
  const fetchMock = mockFetch({
    [URL_DETAIL]: shared,
    [`PUT ${URL_DETAIL}/organization-connection`]: {
      state: "connected",
      reason: null,
    },
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const row = await view.findByRole("group", {
    name: detailCopy.configuration.organization.title,
  });
  expect(within(row).getByText("Connected")).toBeInTheDocument();
  await u.click(
    await view.findByRole("button", {
      name: detailCopy.configuration.organization.newToken,
    })
  );
  await waitFor(() =>
    expect(
      requestBody(fetchMock, "PUT", `${URL_DETAIL}/organization-connection`)
    ).toEqual({ fields: {} })
  );
  expect(
    view.queryByRole("button", {
      name: detailCopy.configuration.organization.disconnect,
    })
  ).not.toBeInTheDocument();
  expect(
    view.queryByRole("textbox", { name: copy.signIn.oauth.authorizationUrl })
  ).not.toBeInTheDocument();
  expect(
    view.getByRole("textbox", { name: copy.signIn.oauth.tokenUrl })
  ).toHaveValue("https://auth.example.com/oauth/v1/token");
});

test.each([
  ["Required for everyone", false, { state: "required" as const }],
  [
    "Required for a group",
    false,
    {
      group_settings: [
        { group_id: 3, group_name: "Sales", state: "required" as const },
      ],
    },
  ],
  ["Available", true, { state: "available" as const }],
])(
  "an integration that is %s can disconnect its organization account: %s",
  async (_label, canDisconnect, access) => {
    mockFetch({
      [URL_DETAIL]: makeDetail({
        auth_mode: "shared",
        organization_status: {
          state: "connected",
          reason: null,
          uses_organization_connection: false,
        },
        ...access,
      }),
    });
    open("configuration");
    const view = await inPanel();
    await view.findByText(detailCopy.configuration.organization.title);
    expect(
      view.queryByRole("button", {
        name: detailCopy.configuration.organization.disconnect,
      }) !== null
    ).toBe(canDisconnect);
    expect(
      view.queryByText(
        detailCopy.configuration.organization.requiredNoDisconnect
      ) !== null
    ).toBe(!canDisconnect);
  }
);

test("shows each header of the template and saves the headers shown", async () => {
  const detail = makeDetail({
    auth_mode: "individual",
    auth_method: "api_key",
    oauth_client: null,
    header_template: {
      "X-Tenant": "{tenant}",
      Authorization: "Bearer {api_key}",
    },
    credential_fields: [
      { key: "tenant", label: "tenant", secret: true },
      { key: "api_key", label: "api key", secret: true },
    ],
  });
  const fetchMock = mockFetch({
    [URL_DETAIL]: detail,
    [`PATCH ${URL_DETAIL}`]: detail,
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const nameLabel = copy.signIn.header.name.title;
  expect(await view.findByLabelText(nameLabel)).toHaveValue("X-Tenant");
  expect(view.getByLabelText(`${nameLabel} 2`)).toHaveValue("Authorization");
  expect(
    view.getByLabelText(`${copy.signIn.header.value.title} 2`)
  ).toHaveValue("Bearer {api_key}");

  await u.click(
    view.getByRole("button", {
      name: copy.signIn.header.remove.replace("{name}", "X-Tenant"),
    })
  );
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);
  await waitFor(() => expect(patchBodies(fetchMock)).toHaveLength(1));
  expect(patchBodies(fetchMock)[0]).toHaveProperty("header_template", {
    Authorization: "Bearer {api_key}",
  });
});

test("shows a header name error on the row that needs it", async () => {
  const detail = makeDetail({
    auth_mode: "individual",
    auth_method: "api_key",
    oauth_client: null,
    header_template: {
      "X-Tenant": "{tenant}",
      Authorization: "Bearer {api_key}",
    },
    credential_fields: [
      { key: "tenant", label: "tenant", secret: true },
      { key: "api_key", label: "api key", secret: true },
    ],
  });
  mockFetch({
    [URL_DETAIL]: detail,
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const nameLabel = copy.signIn.header.name.title;
  await u.clear(await view.findByLabelText(nameLabel));
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);

  const error = await view.findByText(copy.signIn.header.name.error);
  const second = view.getByLabelText(`${nameLabel} 2`);
  expect(
    error.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING
  ).toBeTruthy();
});

function patchBodies(fetchMock: jest.SpyInstance): unknown[] {
  return fetchMock.mock.calls
    .filter(
      ([input, init]) =>
        String(input) === URL_DETAIL && init?.method === "PATCH"
    )
    .map(([, init]) => JSON.parse(String(init?.body)));
}

test("clears a saved client secret from the draft", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail(),
    [`PATCH ${URL_DETAIL}`]: makeDetail(),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const secret = await view.findByLabelText(copy.signIn.oauth.clientSecret);
  await u.type(secret, "secret-2");
  const save = () => view.getByRole("button", { name: "Save the sign-in" });
  await u.click(save());
  await confirmSignInChange(u);
  // The save replaces the sign-in draft.
  await waitFor(() =>
    expect(view.getByLabelText(copy.signIn.oauth.clientSecret)).toHaveValue("")
  );

  // With the secret cleared from the draft, the section has nothing to save.
  expect(
    view.queryByRole("button", { name: "Save the sign-in" })
  ).not.toBeInTheDocument();
  expect(patchBodies(fetchMock)).toHaveLength(1);
});

test("a new client secret alone saves with no reconnect warning", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({
      auth_mode: "individual",
      auth_method: "oauth2",
    }),
    [`PATCH ${URL_DETAIL}`]: makeDetail({
      auth_mode: "individual",
      auth_method: "oauth2",
    }),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  await u.type(
    await view.findByLabelText(copy.signIn.oauth.clientSecret),
    "secret-2"
  );
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));

  await waitFor(() => expect(patchBodies(fetchMock)).toHaveLength(1));
  expect(
    screen.queryByText(detailCopy.configuration.signIn.confirm.title)
  ).not.toBeInTheDocument();
});

test("keeps the saved spec as the server returns it", async () => {
  const saved = {
    ...OPENAPI_VIEW,
    openapi_document: "openapi: 3.1.0\n",
    endpoints: ["GET /reports?limit List all reports"],
  };
  let detail = makeDetail({
    kind: "api",
    shape: "openapi",
    auth_mode: "none",
    auth_method: null,
    oauth_client: null,
    config: OPENAPI_VIEW,
  });
  const fetchMock = mockFetch({
    [URL_DETAIL]: () => detail,
    [`PATCH ${URL_DETAIL}`]: () => {
      detail = { ...detail, config: saved };
      return detail;
    },
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open();
  const view = await inPanel();
  const nameInput = await view.findByRole("textbox", {
    name: "Name for endpoint 1",
  });
  await u.clear(nameInput);
  await u.type(nameInput, "List all reports");
  const save = () => view.getByRole("button", { name: "Save the endpoints" });
  await u.click(save());
  await confirmSignInChange(u);
  await waitFor(() =>
    expect(
      view.getByRole("textbox", { name: "Path for endpoint 1" })
    ).toHaveValue("/reports?limit")
  );
  expect(
    view.getByRole("textbox", { name: "Name for endpoint 1" })
  ).toHaveValue("List all reports");

  // The stored spec, not the one sent, is the base of the next save, so
  // the section has nothing to save.
  expect(
    view.queryByRole("button", { name: "Save the endpoints" })
  ).not.toBeInTheDocument();
  expect(patchBodies(fetchMock)).toHaveLength(1);
});

test("an Advanced scope change asks first, and keeps the other OAuth options", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({
      oauth_client: {
        ...makeDetail().oauth_client!,
        additional_params: { audience: "api" },
        pkce: true,
        token_endpoint_auth_method: "client_secret_basic",
      },
    }),
    [`PATCH ${URL_DETAIL}`]: makeDetail(),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  await openAdvanced(u, view);
  const scopes = await view.findByRole("textbox", {
    name: copy.signIn.oauth.scopes.title,
  });
  expect(
    view.getByRole("combobox", {
      name: copy.signIn.oauth.clientAuthentication.title,
    })
  ).toHaveValue(copy.signIn.oauth.clientAuthentication.basic);
  await u.type(scopes, " write");
  await u.click(
    view.getByRole("button", { name: "Save the advanced settings" })
  );
  // A scope change makes each user connect again, so it asks first.
  expect(
    await screen.findByText(detailCopy.configuration.signIn.confirm.title)
  ).toBeInTheDocument();
  expect(patchBodies(fetchMock)).toHaveLength(0);
  await confirmSignInChange(u);
  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toMatchObject({
      oauth_client: {
        scopes: ["read", "write"],
        additional_params: { audience: "api" },
        pkce: true,
        token_endpoint_auth_method: "client_secret_basic",
      },
    })
  );
});

test("one Advanced Save sends the changed sign-in fields and the transport in one PATCH", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail(),
    [`PATCH ${URL_DETAIL}`]: makeDetail(),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  await openAdvanced(u, view);
  await u.click(
    await view.findByRole("combobox", {
      name: copy.signIn.oauth.clientAuthentication.title,
    })
  );
  await u.click(
    screen.getByRole("option", {
      name: copy.signIn.oauth.clientAuthentication.basic,
    })
  );
  await u.click(
    view.getByRole("combobox", { name: copy.add.mcp.transport.title })
  );
  await u.click(
    screen.getByRole("option", { name: copy.add.mcp.transport.sse })
  );
  await u.click(
    view.getByRole("button", { name: "Save the advanced settings" })
  );

  await waitFor(() => expect(patchBodies(fetchMock)).toHaveLength(1));
  expect(patchBodies(fetchMock)[0]).toEqual({
    auth_mode: "individual",
    auth_method: "oauth2",
    header_template: null,
    oauth_client: {
      provider_mode: "manual",
      authorization_url: "https://linear.app/oauth/authorize",
      token_url: "https://api.linear.app/oauth/token",
      scopes: ["read"],
      additional_params: null,
      pkce: null,
      token_endpoint_auth_method: "client_secret_basic",
      client_id: "client-1",
      client_secret: "abcd...wxyz",
    },
    config: {
      shape: "mcp_server",
      server_url: "https://mcp.linear.app/mcp",
      transport: "SSE",
    },
  });
  // Neither a client authentication nor a transport change asks first.
  expect(
    screen.queryByText(detailCopy.configuration.signIn.confirm.title)
  ).not.toBeInTheDocument();
});

test("an Advanced change from HTTP Basic to Request body saves with no reconnect warning", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({
      oauth_client: {
        ...makeDetail().oauth_client!,
        token_endpoint_auth_method: "client_secret_basic",
      },
    }),
    [`PATCH ${URL_DETAIL}`]: makeDetail(),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  await openAdvanced(u, view);
  await u.click(
    await view.findByRole("combobox", {
      name: copy.signIn.oauth.clientAuthentication.title,
    })
  );
  await u.click(
    screen.getByRole("option", {
      name: copy.signIn.oauth.clientAuthentication.body,
    })
  );
  expect(
    view.queryByRole("button", { name: "Save the sign-in" })
  ).not.toBeInTheDocument();
  await u.click(
    view.getByRole("button", { name: "Save the advanced settings" })
  );
  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toMatchObject({
      oauth_client: { token_endpoint_auth_method: "client_secret_post" },
    })
  );
  expect(
    screen.queryByText(detailCopy.configuration.signIn.confirm.title)
  ).not.toBeInTheDocument();
});

test("keeps every saved header when the API key header changes", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "openapi",
      auth_mode: "shared",
      auth_method: "api_key",
      oauth_client: null,
      config: OPENAPI_VIEW,
      header_template: { Authorization: "Bearer {api_key}", "X-Org": "{org}" },
    }),
    [`PATCH ${URL_DETAIL}`]: makeDetail(),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const value = await view.findByRole("textbox", {
    name: copy.signIn.header.value.title,
  });
  await u.clear(value);
  await u.click(value);
  await u.paste("Token {api_key}");
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);
  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toMatchObject({
      header_template: { "X-Org": "{org}", Authorization: "Token {api_key}" },
    })
  );
  expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).not.toHaveProperty(
    "credential_fields"
  );
});

test("offers only the provider modes the backend accepts", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({
      kind: "api",
      shape: "openapi",
      config: OPENAPI_VIEW,
    }),
    [URL_ACTIONS]: NO_ACTIONS,
  });
  open("configuration");
  const view = await inPanel();
  await view.findByRole("textbox", { name: copy.signIn.oauth.clientId });
  expect(
    view.queryByText(copy.signIn.oauth.providerMode.title)
  ).not.toBeInTheDocument();
});

test("a saved auto-registered client reads as Register automatically and saves no client", async () => {
  // The view sends no client ID or secret for a registered client.
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({
      oauth_client: {
        ...makeDetail().oauth_client!,
        provider_mode: "discovery",
        authorization_url: "",
        token_url: "",
        scopes: null,
        token_endpoint_auth_method: null,
        client_id: null,
        client_secret: null,
      },
    }),
    [`PATCH ${URL_DETAIL}`]: makeDetail(),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const client = await view.findByRole("combobox", {
    name: copy.signIn.oauth.providerMode.title,
  });
  expect(client).toHaveValue("Register automatically");

  await chooseSignIn(u, view, "OAuth", "Organization");
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);

  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toMatchObject({
      auth_mode: "shared",
      oauth_client: {
        provider_mode: "discovery",
        client_id: null,
        client_secret: null,
      },
    })
  );
});

test("a saved discovery client with a client ID reads as the own client and saves the same way", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({
      oauth_client: {
        ...makeDetail().oauth_client!,
        provider_mode: "discovery",
        authorization_url: "",
        token_url: "",
        scopes: null,
        token_endpoint_auth_method: null,
        client_id: "own-client",
        client_secret: "abcd...wxyz",
      },
    }),
    [`PATCH ${URL_DETAIL}`]: makeDetail(),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  expect(
    await view.findByRole("combobox", {
      name: copy.signIn.oauth.providerMode.title,
    })
  ).toHaveValue("Enter client ID and secret");
  expect(
    view.getByRole("textbox", { name: copy.signIn.oauth.clientId })
  ).toHaveValue("own-client");

  await u.type(
    view.getByRole("textbox", { name: copy.signIn.oauth.clientId }),
    "-2"
  );
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);

  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toMatchObject({
      oauth_client: {
        provider_mode: "discovery",
        authorization_url: "",
        token_url: "",
        scopes: null,
        token_endpoint_auth_method: null,
        client_id: "own-client-2",
        client_secret: "abcd...wxyz",
      },
    })
  );
});

test("an MCP server shows Scopes only for a client that the admin enters", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({
      oauth_client: {
        ...makeDetail().oauth_client!,
        provider_mode: "discovery",
        authorization_url: "",
        token_url: "",
        scopes: null,
        client_id: null,
        client_secret: null,
      },
    }),
    [URL_ACTIONS]: NO_ACTIONS,
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const providerMode = await view.findByRole("combobox", {
    name: copy.signIn.oauth.providerMode.title,
  });
  await openAdvanced(u, view);
  expect(
    view.queryByRole("textbox", { name: copy.signIn.oauth.scopes.title })
  ).not.toBeInTheDocument();

  await u.click(providerMode);
  await u.click(screen.getByRole("option", { name: /^Enter all details/ }));
  expect(
    within(view.getByRole("region", { name: copy.add.advanced })).getByRole(
      "textbox",
      { name: copy.signIn.oauth.scopes.title }
    )
  ).toBeInTheDocument();
});

const GOOGLE_ENTRY: CatalogIntegrationView = {
  key: "google_workspace",
  name: "Google Workspace",
  description: "Gmail, Docs and more",
  category: "productivity",
  needs_oauth_client: true,
  onyx_client_available: true,
  redirect_uri: "https://onyx.example.com/oauth/callback",
  console_url: null,
  apis_to_enable: [],
  setup_steps: [
    { text: "Create an OAuth client.", url: null },
    { text: "Add this redirect URI.", url: null, shows: "redirect_uri" },
  ],
  enable_command: null,
  can_set_up: false,
  can_set_up_personally: false,
  products: [],
};

function googleDetail(clientId: string | null) {
  return makeDetail({
    name: "Google Workspace",
    config: {
      shape: "mcp_server",
      server_url: "https://gmailmcp.googleapis.com/mcp/v1",
      transport: "STREAMABLE_HTTP",
      sends_chat_file_ids: false,
      catalog_key: "google_workspace",
      products: [
        {
          key: "gmail",
          name: "Gmail",
          url: "https://gmailmcp.googleapis.com/mcp/v1",
          enabled: true,
          mcp_server_id: 1,
          allowed: true,
          reason: null,
        },
        {
          key: "drive",
          name: "Drive",
          url: "https://drivemcp.googleapis.com/mcp/v1",
          enabled: false,
          mcp_server_id: null,
          allowed: clientId !== null,
          reason: clientId === null ? "needs_own_client" : null,
        },
      ],
      uses_onyx_client: clientId === null,
    },
    oauth_client: {
      provider_mode: clientId === null ? "onyx" : "discovery",
      authorization_url: "",
      token_url: "",
      scopes: null,
      additional_params: null,
      pkce: null,
      token_endpoint_auth_method: null,
      client_id: clientId,
      client_secret: clientId !== null ? "abcd...wxyz" : null,
    },
  });
}

const GOOGLE_ENTRY_PRODUCTS: CatalogIntegrationView = {
  ...GOOGLE_ENTRY,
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
      key: "drive",
      name: "Drive",
      url: "https://drivemcp.googleapis.com/mcp/v1",
      default_on: true,
      allowed: false,
      reason: "needs_own_client",
    },
  ],
};

test("a catalog integration on Onyx's own client switches to the organization's own client", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: googleDetail(null),
    [`PATCH ${URL_DETAIL}`]: googleDetail("own-id"),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
    "/api/integrations/catalog": [GOOGLE_ENTRY_PRODUCTS],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const catalogCopy = copy.catalog;

  const ownClient = await view.findByRole("combobox", { name: CLIENT });
  expect(ownClient).toHaveValue(ONYX_CLIENT);
  expect(
    view.queryByLabelText(copy.signIn.oauth.clientId)
  ).not.toBeInTheDocument();
  expect(
    view.queryByLabelText(copy.signIn.oauth.scopes.title)
  ).not.toBeInTheDocument();
  // A catalog app signs in only with OAuth, so there is no method choice.
  expect(
    view.queryByRole("combobox", { name: METHOD })
  ).not.toBeInTheDocument();

  await toggleOwnClient(u, view);
  const save = () => view.getByRole("button", { name: "Save the sign-in" });
  await u.click(save());
  await confirmSignInChange(u);
  expect(
    await view.findByText(copy.signIn.oauth.clientIdError)
  ).toBeInTheDocument();
  expect(patchBodies(fetchMock)).toHaveLength(0);

  await u.type(view.getByLabelText(copy.signIn.oauth.clientId), "own-id");
  await u.type(
    view.getByLabelText(copy.signIn.oauth.clientSecret),
    "own-secret"
  );
  // The own client makes Drive available, and the admin selects it.
  await u.click(view.getByRole("button", { name: /1 app/ }));
  const drive = view.getByRole("checkbox", { name: "Drive" });
  expect(drive).not.toBeChecked();
  await u.click(drive);
  await u.click(save());
  await confirmSignInChange(u);

  await waitFor(() => expect(patchBodies(fetchMock)).toHaveLength(1));
  expect(patchBodies(fetchMock)[0]).toMatchObject({
    auth_method: "oauth2",
    oauth_client: {
      provider_mode: "discovery",
      client_id: "own-id",
      client_secret: "own-secret",
    },
    config: {
      shape: "mcp_server",
      catalog_key: "google_workspace",
      products: [{ key: "drive", enabled: true }],
    },
  });
});

test("a sign-in save keeps an app off that the admin left off", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: googleDetail("own-id"),
    [`PATCH ${URL_DETAIL}`]: googleDetail("own-id"),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
    "/api/integrations/catalog": [GOOGLE_ENTRY],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();

  await u.type(
    await view.findByLabelText(copy.signIn.oauth.clientSecret),
    "secret-2"
  );
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));

  await waitFor(() => expect(patchBodies(fetchMock)).toHaveLength(1));
  expect(patchBodies(fetchMock)[0]).not.toHaveProperty("config");
});

test("a catalog integration that goes back to Onyx's own client turns off the products that the client cannot use", async () => {
  const detail = googleDetail("own-id");
  if (detail.config.shape !== "mcp_server")
    throw new Error("not an MCP server");
  const fetchMock = mockFetch({
    [URL_DETAIL]: {
      ...detail,
      config: {
        ...detail.config,
        products: detail.config.products.map((product) => ({
          ...product,
          enabled: true,
        })),
      },
    },
    [`PATCH ${URL_DETAIL}`]: googleDetail(null),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
    "/api/integrations/catalog": [
      {
        ...GOOGLE_ENTRY,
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
            key: "drive",
            name: "Drive",
            url: "https://drivemcp.googleapis.com/mcp/v1",
            default_on: false,
            allowed: false,
            reason: "needs_own_client",
          },
        ],
      },
    ],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const ownClient = await view.findByRole("combobox", { name: CLIENT });
  expect(ownClient).toHaveValue(OWN_CLIENT);

  await toggleOwnClient(u, view);
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);

  await waitFor(() => expect(patchBodies(fetchMock)).toHaveLength(1));
  expect(patchBodies(fetchMock)[0]).toMatchObject({
    oauth_client: { provider_mode: "onyx", client_id: null },
    config: {
      shape: "mcp_server",
      catalog_key: "google_workspace",
      products: [{ key: "drive", enabled: false }],
    },
  });
});

test("an app that the admin left off stays off when the client becomes able to serve it", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: googleDetail(null),
    [`PATCH ${URL_DETAIL}`]: googleDetail("own-id"),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
    "/api/integrations/catalog": [GOOGLE_ENTRY_PRODUCTS],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();

  await view.findByRole("combobox", { name: CLIENT });
  await toggleOwnClient(u, view);
  await u.type(view.getByLabelText(copy.signIn.oauth.clientId), "own-id");
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);

  await waitFor(() => expect(patchBodies(fetchMock)).toHaveLength(1));
  expect(patchBodies(fetchMock)[0]).not.toHaveProperty("config");
});

test("a save takes the saved apps, so an app that it turned off stays off after another client change", async () => {
  const product = (
    key: string,
    name: string,
    enabled: boolean,
    allowed: boolean
  ) => ({
    key,
    name,
    url: `https://${key}mcp.googleapis.com/mcp/v1`,
    enabled,
    mcp_server_id: enabled ? 1 : null,
    allowed,
    reason: allowed ? null : ("needs_own_client" as const),
  });
  const withProducts = (
    detail: ReturnType<typeof googleDetail>,
    products: ReturnType<typeof product>[]
  ) =>
    detail.config.shape === "mcp_server"
      ? { ...detail, config: { ...detail.config, products } }
      : detail;
  const saved = withProducts(googleDetail(null), [
    product("gmail", "Gmail", true, true),
    product("docs", "Docs", false, true),
    product("drive", "Drive", false, false),
  ]);
  let current = withProducts(googleDetail("own-id"), [
    product("gmail", "Gmail", true, true),
    product("docs", "Docs", true, true),
    product("drive", "Drive", true, true),
  ]);
  const fetchMock = mockFetch({
    [URL_DETAIL]: () => current,
    [`PATCH ${URL_DETAIL}`]: () => {
      current = saved;
      return saved;
    },
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
    "/api/integrations/catalog": [
      {
        ...GOOGLE_ENTRY_PRODUCTS,
        products: [
          ...GOOGLE_ENTRY_PRODUCTS.products,
          {
            key: "docs",
            name: "Docs",
            url: "https://docsmcp.googleapis.com/mcp/v1",
            default_on: true,
            allowed: true,
            reason: null,
          },
        ],
      },
    ],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();

  await u.click(await view.findByRole("button", { name: /3 apps/ }));
  await u.click(view.getByRole("checkbox", { name: "Docs" }));
  const ownClient = view.getByRole("combobox", { name: CLIENT });
  await toggleOwnClient(u, view);
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);
  await waitFor(() => expect(patchBodies(fetchMock)).toHaveLength(1));

  // The saved sign-in replaces the draft, so read the client again.
  const savedClient = () => view.getByRole("combobox", { name: CLIENT });
  await waitFor(() => expect(savedClient()).toHaveValue(ONYX_CLIENT));
  await toggleOwnClient(u, view);
  expect(savedClient()).toHaveValue(OWN_CLIENT);
  expect(
    await view.findByRole("checkbox", { name: "Drive" })
  ).not.toBeChecked();
  expect(view.getByRole("checkbox", { name: "Gmail" })).toBeChecked();
});

test("the Apps card turns on an app that the admin left off at setup", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: googleDetail("own-id"),
    [`PATCH ${URL_DETAIL}`]: googleDetail("own-id"),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
    "/api/integrations/catalog": [GOOGLE_ENTRY_PRODUCTS],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();

  const save = () => view.getByRole("button", { name: "Save the apps" });
  await u.click(await view.findByRole("button", { name: /1 app/ }));
  expect(
    view.queryByRole("button", { name: "Save the apps" })
  ).not.toBeInTheDocument();
  await u.click(view.getByRole("checkbox", { name: "Drive" }));
  expect(view.getByRole("button", { name: /2 apps/ })).toBeInTheDocument();
  await u.click(save());

  await waitFor(() => expect(patchBodies(fetchMock)).toHaveLength(1));
  expect(patchBodies(fetchMock)[0]).toMatchObject({
    config: {
      catalog_key: "google_workspace",
      products: [{ key: "drive", enabled: true }],
    },
  });
});

test("a catalog sign-in Save shows with a sign-in or app change", async () => {
  mockFetch({
    [URL_DETAIL]: googleDetail("own-id"),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
    "/api/integrations/catalog": [GOOGLE_ENTRY_PRODUCTS],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const save = () => view.queryByRole("button", { name: "Save the sign-in" });
  await u.click(await view.findByRole("button", { name: /1 app/ }));
  expect(save()).not.toBeInTheDocument();

  await u.click(view.getByRole("checkbox", { name: "Drive" }));
  expect(save()).toBeEnabled();
});

test("the Apps Save waits for an unsaved client change, which the sign-in Save sends with the apps", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: googleDetail(null),
    [`PATCH ${URL_DETAIL}`]: googleDetail("own-id"),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
    "/api/integrations/catalog": [GOOGLE_ENTRY_PRODUCTS],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();

  await view.findByRole("combobox", { name: CLIENT });
  await toggleOwnClient(u, view);
  await u.type(view.getByLabelText(copy.signIn.oauth.clientId), "own-id");
  await u.click(view.getByRole("button", { name: /1 app/ }));
  await u.click(view.getByRole("checkbox", { name: "Drive" }));
  await u.click(view.getByRole("checkbox", { name: "Gmail" }));
  expect(view.getByRole("button", { name: "Save the apps" })).toBeDisabled();

  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);
  await waitFor(() => expect(patchBodies(fetchMock)).toHaveLength(1));
  expect(patchBodies(fetchMock)[0]).toMatchObject({
    oauth_client: { provider_mode: "discovery", client_id: "own-id" },
    config: {
      products: [
        { key: "gmail", enabled: false },
        { key: "drive", enabled: true },
      ],
    },
  });
});

test("a client that serves none of the selected apps asks for an app, and the Apps card offers the ones it serves", async () => {
  const detail = googleDetail("own-id");
  if (detail.config.shape !== "mcp_server")
    throw new Error("not an MCP server");
  const fetchMock = mockFetch({
    [URL_DETAIL]: {
      ...detail,
      config: {
        ...detail.config,
        products: detail.config.products.map((product) => ({
          ...product,
          enabled: product.key === "drive",
        })),
      },
    },
    [`PATCH ${URL_DETAIL}`]: googleDetail(null),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
    "/api/integrations/catalog": [GOOGLE_ENTRY_PRODUCTS],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();

  await view.findByRole("combobox", { name: CLIENT });
  await toggleOwnClient(u, view);
  const saveSignIn = () =>
    view.getByRole("button", { name: "Save the sign-in" });
  await u.click(saveSignIn());
  expect(
    await view.findByText(copy.catalog.products.required)
  ).toBeInTheDocument();
  expect(patchBodies(fetchMock)).toHaveLength(0);

  await u.click(view.getByRole("button", { name: /0 apps/ }));
  await u.click(view.getByRole("checkbox", { name: "Gmail" }));
  await u.click(saveSignIn());
  await confirmSignInChange(u);

  await waitFor(() => expect(patchBodies(fetchMock)).toHaveLength(1));
  expect(patchBodies(fetchMock)[0]).toMatchObject({
    oauth_client: { provider_mode: "onyx" },
    config: {
      products: [
        { key: "gmail", enabled: true },
        { key: "drive", enabled: false },
      ],
    },
  });
});

test("a catalog integration on its own client replaces the secret and keeps the client ID", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: googleDetail("client-1"),
    [`PATCH ${URL_DETAIL}`]: googleDetail("client-1"),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
    "/api/integrations/catalog": [
      { ...GOOGLE_ENTRY, onyx_client_available: false },
    ],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const catalogCopy = copy.catalog;

  const clientId = await view.findByLabelText(copy.signIn.oauth.clientId);
  expect(clientId).toHaveValue("client-1");
  expect(
    view.queryByRole("combobox", { name: CLIENT })
  ).not.toBeInTheDocument();
  expect(view.getByText(catalogCopy.steps.redirectUri)).toBeInTheDocument();
  await u.type(view.getByLabelText(copy.signIn.oauth.clientSecret), "secret-2");
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);

  await waitFor(() => expect(patchBodies(fetchMock)).toHaveLength(1));
  expect(patchBodies(fetchMock)[0]).toMatchObject({
    oauth_client: {
      provider_mode: "discovery",
      client_id: "client-1",
      client_secret: "secret-2",
    },
  });
});

test("a catalog integration saved on Onyx's own client takes the organization's client when Onyx's client is gone", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: googleDetail(null),
    [`PATCH ${URL_DETAIL}`]: googleDetail("own-id"),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
    "/api/integrations/catalog": [
      { ...GOOGLE_ENTRY, onyx_client_available: false },
    ],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const catalogCopy = copy.catalog;

  const clientId = await view.findByLabelText(copy.signIn.oauth.clientId);
  expect(
    view.queryByRole("combobox", { name: CLIENT })
  ).not.toBeInTheDocument();
  await u.type(clientId, "own-id");
  await u.type(
    view.getByLabelText(copy.signIn.oauth.clientSecret),
    "own-secret"
  );
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);

  await waitFor(() => expect(patchBodies(fetchMock)).toHaveLength(1));
  expect(patchBodies(fetchMock)[0]).toMatchObject({
    oauth_client: {
      provider_mode: "discovery",
      client_id: "own-id",
      client_secret: "own-secret",
    },
  });
});

test("an unrelated save keeps the manual OAuth client of a server that matches the catalog", async () => {
  const detail = googleDetail("client-1");
  const manual = {
    ...detail,
    oauth_client: {
      ...detail.oauth_client!,
      provider_mode: "manual" as const,
      authorization_url: "https://accounts.example.com/authorize",
      token_url: "https://accounts.example.com/token",
      scopes: ["mail"],
    },
  };
  const fetchMock = mockFetch({
    [URL_DETAIL]: manual,
    [`PATCH ${URL_DETAIL}`]: manual,
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
    "/api/integrations/catalog": [GOOGLE_ENTRY],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  // The manual client keeps its own fields, not the catalog's choices.
  expect(
    await view.findByRole("textbox", {
      name: copy.signIn.oauth.authorizationUrl,
    })
  ).toHaveValue("https://accounts.example.com/authorize");
  await saveDescription(u, "Mail and files");

  await waitFor(() => expect(patchBodies(fetchMock)).toHaveLength(1));
  expect(patchBodies(fetchMock)[0]).not.toHaveProperty("oauth_client");
});

test("a manual OAuth client on a server that matches the catalog keeps the sign-in fields", async () => {
  const detail = makeDetail({
    config: {
      shape: "mcp_server",
      server_url: "https://mcp.linear.app/mcp",
      transport: "STREAMABLE_HTTP",
      sends_chat_file_ids: false,
      catalog_key: "linear",
      products: [],
      uses_onyx_client: false,
    },
  });
  const fetchMock = mockFetch({
    [URL_DETAIL]: detail,
    [`PATCH ${URL_DETAIL}`]: detail,
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
    "/api/integrations/catalog": [
      {
        ...GOOGLE_ENTRY,
        key: "linear",
        name: "Linear",
        needs_oauth_client: false,
        onyx_client_available: false,
      },
    ],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();

  const clientId = await view.findByRole("textbox", {
    name: copy.signIn.oauth.clientId,
  });
  expect(clientId).toHaveValue("client-1");
  expect(
    view.getByRole("combobox", { name: copy.signIn.oauth.providerMode.title })
  ).toBeInTheDocument();
  await u.clear(clientId);
  await u.type(clientId, "client-2");
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);

  await waitFor(() => expect(patchBodies(fetchMock)).toHaveLength(1));
  expect(patchBodies(fetchMock)[0]).toMatchObject({
    auth_method: "oauth2",
    oauth_client: {
      provider_mode: "manual",
      authorization_url: "https://linear.app/oauth/authorize",
      client_id: "client-2",
    },
  });
});

test("a client change keeps the saved transport of a catalog integration", async () => {
  const detail = googleDetail("own-id");
  if (detail.config.shape !== "mcp_server")
    throw new Error("not an MCP server");
  const sse = {
    ...detail,
    config: {
      ...detail.config,
      transport: "SSE" as const,
      products: detail.config.products.map((product) => ({
        ...product,
        enabled: true,
      })),
    },
  };
  const fetchMock = mockFetch({
    [URL_DETAIL]: sse,
    [`PATCH ${URL_DETAIL}`]: sse,
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
    "/api/integrations/catalog": [GOOGLE_ENTRY_PRODUCTS],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  // Onyx's own client cannot serve Drive, so the save turns it off.
  await view.findByRole("combobox", { name: CLIENT });
  await toggleOwnClient(u, view);
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);

  await waitFor(() => expect(patchBodies(fetchMock)).toHaveLength(1));
  expect(patchBodies(fetchMock)[0]).toMatchObject({
    config: {
      shape: "mcp_server",
      catalog_key: "google_workspace",
      transport: "SSE",
      products: [{ key: "drive", enabled: false }],
    },
  });
});
test("a section save keeps the drafts of the other sections", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail(),
    [`PATCH ${URL_DETAIL}`]: makeDetail(),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  await u.type(
    await view.findByRole("textbox", { name: copy.signIn.oauth.clientId }),
    "-2"
  );
  await saveDescription(u, "Track issues");

  await waitFor(() =>
    expect(patchBodies(fetchMock)).toEqual([{ description: "Track issues" }])
  );
  expect(
    (await inPanel()).getByRole("textbox", {
      name: copy.signIn.oauth.clientId,
    })
  ).toHaveValue("client-1-2");
});

test("keeps a configuration draft across a tab switch", async () => {
  mockFetch({ [URL_DETAIL]: makeDetail(), [URL_ACTIONS]: NO_ACTIONS });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const clientId = await view.findByRole("textbox", {
    name: copy.signIn.oauth.clientId,
  });
  await u.type(clientId, "-2");
  await u.click(screen.getByRole("tab", { name: detailCopy.tabs.overview }));
  await u.click(
    screen.getByRole("tab", { name: detailCopy.tabs.configuration })
  );
  expect(
    (await inPanel()).getByRole("textbox", {
      name: copy.signIn.oauth.clientId,
    })
  ).toHaveValue("client-1-2");
});

test("the Overview description is edited in place, and Esc or Cancel keeps the saved one", async () => {
  let stored = makeDetail({ description: "Manage issues" });
  const fetchMock = mockFetch({
    [URL_DETAIL]: () => stored,
    [`PATCH ${URL_DETAIL}`]: (init?: RequestInit) => {
      const body = JSON.parse(String(init?.body ?? "{}")) as {
        description: string | null;
      };
      stored = { ...stored, description: body.description };
      return stored;
    },
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": () => [stored],
    "/api/integrations": () => [],
  });
  const u = user();
  open();
  const view = await inPanel();
  const edit = await view.findByRole("button", {
    name: detailCopy.overview.editDescription,
  });
  await u.click(edit);
  const field = view.getByRole("textbox", { name: copy.add.description.title });
  await waitFor(() => expect(field).toHaveFocus());
  await u.type(field, " fast{Escape}");
  expect(
    view.queryByRole("textbox", { name: copy.add.description.title })
  ).not.toBeInTheDocument();
  expect(view.getByText("Manage issues")).toBeInTheDocument();

  await u.click(
    view.getByRole("button", { name: detailCopy.overview.editDescription })
  );
  const again = view.getByRole("textbox", { name: copy.add.description.title });
  await u.clear(again);
  await u.type(again, "Track engineering bugs");
  await u.click(view.getByRole("button", { name: "Save the description" }));

  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toEqual({
      description: "Track engineering bugs",
    })
  );
  expect(await view.findByText("Track engineering bugs")).toBeInTheDocument();
});

test("an empty description offers a muted Add a description that opens the editor beside the pencil", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({ description: null }),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open();
  const view = await inPanel();
  const pencil = await view.findByRole("button", {
    name: detailCopy.overview.editDescription,
  });
  // The pencil is an icon button, as on the server URL and the title.
  expect(pencil).not.toHaveTextContent("Edit");
  expect(
    within(
      view.getByRole("region", { name: detailCopy.overview.facts })
    ).getByRole("button", { name: detailCopy.overview.editSignIn })
  ).not.toHaveTextContent("Edit");
  // The prompt starts at the left edge, where a description starts; the
  // row does not stretch it across the card.
  const prompt = view.getByRole("button", {
    name: detailCopy.overview.addDescription,
  });
  expect(prompt.closest(".flex-col")).toHaveClass("items-start");
  await u.click(prompt);
  const field = view.getByRole("textbox", { name: copy.add.description.title });
  await waitFor(() => expect(field).toHaveFocus());
  expect(field).toHaveValue("");
});

test("a refused description save shows the reason under the field and keeps the text", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({ description: "Manage issues" }),
    [`PATCH ${URL_DETAIL}`]: () =>
      new Response(JSON.stringify({ detail: "The description is too long." }), {
        status: 422,
      }),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open();
  const view = await inPanel();
  await u.click(
    await view.findByRole("button", {
      name: detailCopy.overview.editDescription,
    })
  );
  const field = view.getByRole("textbox", { name: copy.add.description.title });
  await u.type(field, " fast");
  await u.click(view.getByRole("button", { name: "Save the description" }));

  expect(await view.findByRole("alert")).toHaveTextContent(
    "The description is too long."
  );
  expect(field).toHaveValue("Manage issues fast");
});

test("a cleared description saves as none", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({ description: "Manage issues" }),
    [`PATCH ${URL_DETAIL}`]: makeDetail({ description: null }),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open();
  const view = await inPanel();
  await u.click(
    await view.findByRole("button", {
      name: detailCopy.overview.editDescription,
    })
  );
  await u.clear(
    view.getByRole("textbox", { name: copy.add.description.title })
  );
  await u.click(view.getByRole("button", { name: "Save the description" }));
  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toEqual({
      description: null,
    })
  );
});

test("hides the URL, description and fact edits on Overview when read-only", async () => {
  mockFetch({ [URL_DETAIL]: makeDetail({ can_manage: false }) });
  open();
  const view = await inPanel();
  expect(await view.findByText("Manage issues")).toBeInTheDocument();
  expect(
    view.queryByRole("button", { name: detailCopy.overview.editDescription })
  ).not.toBeInTheDocument();
  expect(
    view.queryByRole("button", { name: copy.add.editUrl })
  ).not.toBeInTheDocument();
  expect(
    view.queryByRole("button", { name: detailCopy.overview.editSignIn })
  ).not.toBeInTheDocument();
});

test("a sign-in that another admin saved replaces a sign-in draft with no change", async () => {
  const noSignIn = makeDetail({
    auth_mode: "none",
    auth_method: null,
    oauth_client: null,
  });
  let reads = 0;
  const fetchMock = mockFetch({
    // Another admin turns off the sign-in after the first read.
    [URL_DETAIL]: () => (++reads === 1 ? makeDetail() : noSignIn),
    [`PATCH ${URL_DETAIL}`]: () => noSignIn,
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  await (await inPanel()).findByRole("combobox", { name: METHOD });
  await saveDescription(u, "Track issues");
  const view = await inPanel();
  await waitFor(() =>
    expect(view.getByRole("combobox", { name: METHOD })).toHaveValue(
      "No sign-in"
    )
  );
  // The draft is the saved sign-in, so its Save has nothing to send.
  expect(
    view.queryByRole("button", { name: "Save the sign-in" })
  ).not.toBeInTheDocument();
  expect(patchBodies(fetchMock)).toHaveLength(1);
});

test("a sign-in save resets the Send As choice to the saved headers", async () => {
  const shared = makeDetail({
    kind: "api",
    shape: "openapi",
    auth_mode: "shared",
    auth_method: "api_key",
    oauth_client: null,
    config: OPENAPI_VIEW,
    header_template: { Authorization: "Bearer {api_key}" },
  });
  let current = shared;
  mockFetch({
    [URL_DETAIL]: () => current,
    [`PATCH ${URL_DETAIL}`]: () => {
      current = {
        ...shared,
        auth_mode: "none",
        auth_method: null,
        header_template: null,
      };
      return current;
    },
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  await u.click(
    await view.findByRole("combobox", { name: copy.signIn.sendAsTitle })
  );
  await u.click(
    await screen.findByRole("option", { name: "Authorization (no prefix)" })
  );
  await chooseSignIn(u, view, "No sign-in");
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);
  await waitFor(() =>
    expect(view.getByRole("combobox", { name: METHOD })).toHaveValue(
      "No sign-in"
    )
  );
  // The save ends, and the saved sign-in leaves nothing to save.
  await waitFor(() =>
    expect(
      view.queryByRole("button", { name: "Save the sign-in" })
    ).not.toBeInTheDocument()
  );
  await chooseSignIn(u, view, "API key", "Organization");

  expect(
    view.getByRole("combobox", { name: copy.signIn.sendAsTitle })
  ).toHaveValue("Authorization: Bearer");
});

describe("connection test", () => {
  const RESULT = { status_code: 401, detail: "bad key", action_count: 3 };

  test("after Add, the page runs the test once and shows the result in a toast", async () => {
    const toastError = jest.spyOn(toast, "error");
    const fetchMock = mockFetch({
      [URL_DETAIL]: makeDetail({ can_manage: true }),
      [URL_ACTIONS]: NO_ACTIONS,
      [`POST ${URL_DETAIL}/test`]: { outcome: "failed", ...RESULT },
      "/api/admin/integrations": [],
    });
    open("actions&test=1");

    // The service refused the key: plain words, not the raw answer.
    await waitFor(() =>
      expect(toastError).toHaveBeenCalledWith(
        "Linear refused the sign-in. Connect it again."
      )
    );
    expect(window.location.search).toBe("?tab=actions");
    expect(
      fetchMock.mock.calls.filter(([input]) => String(input).endsWith("/test"))
    ).toHaveLength(1);
  });

  test("a 403 says the sign-in may lack permission, not that it was refused", async () => {
    const toastError = jest.spyOn(toast, "error");
    mockFetch({
      [URL_DETAIL]: makeDetail({ can_manage: true }),
      [URL_ACTIONS]: NO_ACTIONS,
      [`POST ${URL_DETAIL}/test`]: {
        outcome: "failed",
        status_code: 403,
        detail: null,
        action_count: 1,
      },
      "/api/admin/integrations": [],
    });
    open("actions&test=1");

    await waitFor(() =>
      expect(toastError).toHaveBeenCalledWith(
        "Linear refused this request. The sign-in may not have permission for it."
      )
    );
  });

  test("a refused test of an integration with no sign-in asks for no reconnect", async () => {
    const toastError = jest.spyOn(toast, "error");
    mockFetch({
      [URL_DETAIL]: makeDetail({
        can_manage: true,
        auth_mode: "none",
        auth_method: null,
      }),
      [URL_ACTIONS]: NO_ACTIONS,
      [`POST ${URL_DETAIL}/test`]: {
        outcome: "failed",
        status_code: 403,
        detail: null,
        action_count: 1,
      },
      "/api/admin/integrations": [],
    });
    open("actions&test=1");

    await waitFor(() =>
      expect(toastError).toHaveBeenCalledWith(
        "The test call failed with HTTP 403.",
        { description: undefined }
      )
    );
  });

  test("a failed test with no status shows the detail once, with no title", async () => {
    const toastError = jest.spyOn(toast, "error");
    mockFetch({
      [URL_DETAIL]: makeDetail({ can_manage: true }),
      [URL_ACTIONS]: NO_ACTIONS,
      [`POST ${URL_DETAIL}/test`]: {
        outcome: "failed",
        status_code: null,
        detail: "Linear refused the sign-in. Connect it again.",
        action_count: 0,
      },
      "/api/admin/integrations": [],
    });
    open("actions&test=1");

    await waitFor(() =>
      expect(toastError).toHaveBeenCalledWith(
        "Linear refused the sign-in. Connect it again."
      )
    );
    expect(toastError).toHaveBeenCalledTimes(1);
  });

  test("a test that ends after the actions loaded loads them again", async () => {
    let actionsRead: () => void = () => {};
    const actionsLoaded = new Promise<void>((resolve) => {
      actionsRead = resolve;
    });
    let reads = 0;
    mockFetch({
      [URL_DETAIL]: makeDetail({ can_manage: true }),
      [URL_ACTIONS]: () => {
        reads += 1;
        actionsRead();
        return reads === 1
          ? NO_ACTIONS
          : { default_policy: null, actions: [makeAction()] };
      },
      // The MCP test loads the tools after the tab read none.
      [`POST ${URL_DETAIL}/test`]: async () => {
        await actionsLoaded;
        return { outcome: "passed", ...RESULT };
      },
      "/api/admin/integrations": [],
      // The user has no connection to show, so the tab lists the actions.
      "/api/integrations": [],
    });
    open("actions&test=1");

    expect(
      await (await inPanel()).findByText(makeAction().display_name)
    ).toBeInTheDocument();
  });

  test("Test on a safe action calls only that action", async () => {
    const toastSuccess = jest.spyOn(toast, "success");
    mockFetch({
      [URL_DETAIL]: makeDetail({ can_manage: true }),
      [URL_ACTIONS]: {
        default_policy: null,
        actions: [
          makeAction({ can_test: true }),
          makeAction({
            id: 2,
            key: "get",
            display_name: "Get",
            can_test: false,
          }),
        ],
      },
      [`POST ${URL_DETAIL}/test?action_id=1`]: {
        outcome: "passed",
        ...RESULT,
      },
      "/api/admin/integrations": [],
    });
    const u = user();
    open("actions");
    const view = await inPanel();

    await u.click(
      await view.findByRole("button", { name: "Test List issues" })
    );
    // One action passed: the message does not count the other actions.
    await waitFor(() =>
      expect(toastSuccess).toHaveBeenCalledWith(detailCopy.testActionPassed)
    );
  });
});

describe("the organization account", () => {
  const configCopy = detailCopy.configuration;
  const KEY_FIELD = { key: "api_key", label: "API Key", secret: true };
  const orgKey = (state: "not_set_up" | "needs_reconnect") =>
    makeDetail({
      can_manage: true,
      auth_mode: "shared",
      auth_method: "api_key",
      oauth_client: null,
      header_template: { Authorization: "Bearer {api_key}" },
      credential_fields: [KEY_FIELD],
      organization_status: {
        state,
        reason:
          state === "needs_reconnect"
            ? "The service refused the sign-in. Connect it again."
            : "Connect the account of the organization.",
        uses_organization_connection: true,
      },
      setup_reason: "organization_not_connected",
      message:
        state === "needs_reconnect"
          ? "The service refused the sign-in. Connect it again."
          : null,
    });

  test("a Test before the organization account is connected tells the admin to connect it", async () => {
    const toastInfo = jest.spyOn(toast, "info");
    mockFetch({
      [URL_DETAIL]: orgKey("not_set_up"),
      [URL_ACTIONS]: NO_ACTIONS,
      [`POST ${URL_DETAIL}/test`]: {
        outcome: "not_connected",
        detail: "Linear is not set up for your organization. Ask your admin.",
        action_count: 0,
      },
      "/api/admin/integrations": [],
    });
    const u = user();
    open();

    await u.click(
      await screen.findByRole("button", {
        name: "Test the connection of Linear",
      })
    );

    await waitFor(() => expect(toastInfo).toHaveBeenCalled());
    const [message, options] = toastInfo.mock.calls[0]!;
    expect(message).toBe("Connect the organization account first.");
    expect(options?.description).toBeUndefined();
    expect(options?.action?.label).toBe(detailCopy.actions.connectFirst.open);
    act(() => options?.action?.onClick());
    expect(window.location.search).toBe("?tab=configuration");
    // The Sign-in section, which holds the organization account, is below
    // the fold: Open Configuration goes to it.
    await waitFor(() =>
      expect(document.activeElement).toHaveAttribute(
        "aria-label",
        copy.signIn.title
      )
    );
    expect(Element.prototype.scrollIntoView).toHaveBeenCalled();
  });

  test("Open Configuration on a toast from Configuration opens it again from Overview", async () => {
    const toastInfo = jest.spyOn(toast, "info");
    mockFetch({
      [URL_DETAIL]: orgKey("not_set_up"),
      [URL_ACTIONS]: NO_ACTIONS,
      [`POST ${URL_DETAIL}/test`]: {
        outcome: "not_connected",
        detail: "Linear is not set up for your organization. Ask your admin.",
        action_count: 0,
      },
      "/api/admin/integrations": [],
    });
    const u = user();
    open("configuration");
    await inPanel();
    await u.click(
      await screen.findByRole("button", {
        name: "Test the connection of Linear",
      })
    );
    await waitFor(() => expect(toastInfo).toHaveBeenCalled());
    await u.click(screen.getByRole("tab", { name: detailCopy.tabs.overview }));
    expect(window.location.search).not.toBe("?tab=configuration");

    act(() => toastInfo.mock.calls[0]![1]?.action?.onClick());

    expect(window.location.search).toBe("?tab=configuration");
  });

  test("a Test of a refused organization key says so, and offers Open Configuration", async () => {
    const toastInfo = jest.spyOn(toast, "info");
    mockFetch({
      [URL_DETAIL]: orgKey("needs_reconnect"),
      [URL_ACTIONS]: NO_ACTIONS,
      [`POST ${URL_DETAIL}/test`]: {
        outcome: "not_connected",
        detail: "Reconnect.",
        action_count: 0,
      },
      "/api/admin/integrations": [],
    });
    const u = user();
    open();

    await u.click(
      await screen.findByRole("button", {
        name: "Test the connection of Linear",
      })
    );

    await waitFor(() => expect(toastInfo).toHaveBeenCalled());
    expect(toastInfo.mock.calls[0]![0]).toBe(
      "Linear refused the key. Connect it again."
    );
  });

  test("a refused organization key reads Needs reconnect, and the key field says why", async () => {
    mockFetch({
      [URL_DETAIL]: orgKey("needs_reconnect"),
      "/api/admin/integrations": [],
    });
    open("configuration");
    const view = await inPanel();

    expect(await screen.findAllByText("Needs reconnect")).not.toHaveLength(0);
    expect(await view.findByLabelText("API Key")).toBeInTheDocument();
    expect(
      view.getByText("The service refused the key. Connect it again.")
    ).toBeInTheDocument();
    expect(view.queryByText("Not connected")).not.toBeInTheDocument();
    expect(
      view.queryByText("The service refused the sign-in. Connect it again.")
    ).not.toBeInTheDocument();
    expect(
      view.queryByRole("button", { name: configCopy.organization.reconnect })
    ).not.toBeInTheDocument();
    expect(
      view.queryByRole("button", { name: configCopy.organization.connect })
    ).not.toBeInTheDocument();
    expect(
      view.queryByRole("button", { name: configCopy.organization.disconnect })
    ).not.toBeInTheDocument();
  });

  test("a refused organization key shows under the key field", async () => {
    const toastError = jest.spyOn(toast, "error");
    mockFetch({
      [URL_DETAIL]: orgKey("not_set_up"),
      [`PATCH ${URL_DETAIL}`]: new Response(
        JSON.stringify({
          detail: "Linear refused the key. Check it and try again.",
          error_code: "CREDENTIAL_INVALID",
        }),
        { status: 400 }
      ),
      "/api/admin/integrations": [],
    });
    const u = user();
    open("configuration");
    const view = await inPanel();

    await u.type(await view.findByLabelText("API Key"), "wrong");
    await u.click(view.getByRole("button", { name: "Save the sign-in" }));

    expect(await view.findByText(copy.signIn.keyRefused)).toBeInTheDocument();
    expect(toastError).not.toHaveBeenCalled();
  });

  test("a refused organization key does not stay after another sign-in is saved", async () => {
    let current = orgKey("not_set_up");
    mockFetch({
      [URL_DETAIL]: () => current,
      // The key is refused; another save goes through.
      [`PATCH ${URL_DETAIL}`]: (init?: RequestInit) =>
        String(init?.body).includes("organization_fields")
          ? new Response(
              JSON.stringify({
                detail: "Linear refused the key. Check it and try again.",
                error_code: "CREDENTIAL_INVALID",
              }),
              { status: 400 }
            )
          : current,
      "/api/admin/integrations": [],
    });
    const u = user();
    open("configuration");
    const view = await inPanel();
    await u.type(await view.findByLabelText("API Key"), "wrong");
    await u.click(view.getByRole("button", { name: "Save the sign-in" }));
    expect(await view.findByText(copy.signIn.keyRefused)).toBeInTheDocument();

    // Another admin moves the integration to another server.
    current = {
      ...current,
      config: {
        shape: "mcp_server",
        server_url: "https://b.example.com/mcp",
        transport: "STREAMABLE_HTTP",
        sends_chat_file_ids: false,
        catalog_key: null,
        products: [],
        uses_onyx_client: false,
      },
    };
    await saveDescription(u, "Track issues");

    await waitFor(() =>
      expect(
        within(overviewPanel()).getByRole("textbox", {
          name: copy.add.mcp.url.title,
        })
      ).toHaveValue("https://b.example.com/mcp")
    );
    expect(
      (await inPanel()).queryByText(copy.signIn.keyRefused)
    ).not.toBeInTheDocument();
  });
});

describe("the admin's own account", () => {
  const KEY_FIELD = { key: "api_key", label: "API Key", secret: true };
  const PERSONAL = makeDetail({
    can_manage: true,
    auth_mode: "individual",
    auth_method: "api_key",
    oauth_client: null,
    header_template: { Authorization: "Bearer {api_key}" },
    credential_fields: [KEY_FIELD],
  });
  const member = (state: "connected" | "not_connected") =>
    makeMemberIntegration({
      auth_method: "api_key",
      credential_fields: [KEY_FIELD],
      status: { state, reason: null, uses_organization_connection: false },
      access: makeAccess({ state, reason: null }),
    });
  const myCopy = detailCopy.myAccount;

  test("Connect my account signs the admin in and loads the actions at once", async () => {
    let connected = false;
    let actionReads = 0;
    const fetchMock = mockFetch({
      [URL_DETAIL]: PERSONAL,
      [URL_ACTIONS]: () => {
        actionReads += 1;
        return connected
          ? { default_policy: null, actions: [makeAction()] }
          : NO_ACTIONS;
      },
      "/api/integrations": () => [
        member(connected ? "connected" : "not_connected"),
      ],
      "PUT /api/integrations/1/connection": () => {
        connected = true;
        return { state: "connected", reason: null };
      },
      "/api/admin/integrations": [],
      "/api/admin/integrations/requested": [],
    });
    const u = user();
    open("actions");
    const view = await inPanel();

    // The header and the Actions tab both offer Connect.
    const [connect] = await screen.findAllByRole("button", {
      name: myCopy.connect,
    });
    // No gear: this is the page where the integration is edited.
    expect(headerActionNames()).toEqual([
      "Delete integration",
      "Test the connection of Linear",
      myCopy.connect,
    ]);
    expect(headerActions()[2]).toHaveAttribute(
      "data-interactive-prominence",
      "primary"
    );
    await u.click(connect!);
    await u.type(await screen.findByLabelText("API Key"), "my-key");
    expect(
      screen.getByRole("dialog", {
        description: "Enter your API key. Only you use it.",
      })
    ).toBeInTheDocument();
    await u.click(
      screen.getByRole("button", {
        name: "Connect",
      })
    );

    expect(
      await view.findByText(makeAction().display_name)
    ).toBeInTheDocument();
    expect(actionReads).toBeGreaterThan(1);
    expect(
      requestBody(fetchMock, "PUT", "/api/integrations/1/connection")
    ).toEqual({ fields: { api_key: "my-key" } });
    expect(
      await screen.findByRole("button", { name: myCopy.disconnect })
    ).toBeInTheDocument();
  });

  test("Disconnect of an account that a plugin uses asks first", async () => {
    mockFetch({
      [URL_DETAIL]: PERSONAL,
      [URL_ACTIONS]: NO_ACTIONS,
      "/api/integrations": [
        { ...member("connected"), used_by_plugins: ["Sales Kit"] },
      ],
      "/api/admin/integrations": [],
    });
    open();

    await setupUser().click(
      await screen.findByRole("button", { name: myCopy.disconnect })
    );
    expect(await screen.findByRole("dialog")).toHaveTextContent("Sales Kit");
  });

  test("Disconnect my account is a neutral button with no icon", async () => {
    mockFetch({
      [URL_DETAIL]: PERSONAL,
      [URL_ACTIONS]: NO_ACTIONS,
      "/api/integrations": [member("connected")],
      "/api/admin/integrations": [],
    });
    open();

    const disconnect = await screen.findByRole("button", {
      name: myCopy.disconnect,
    });
    expect(disconnect).toHaveAttribute("data-interactive-variant", "default");
    expect(disconnect).toHaveAttribute(
      "data-interactive-prominence",
      "secondary"
    );
    expect(disconnect.querySelector("svg")).toBeNull();
    expect(headerActionNames().at(-1)).toBe(myCopy.disconnect);
  });

  test("a Test that needs the admin's own sign-in is informational and offers Connect", async () => {
    const toastInfo = jest.spyOn(toast, "info");
    const toastError = jest.spyOn(toast, "error");
    mockFetch({
      [URL_DETAIL]: PERSONAL,
      [URL_ACTIONS]: NO_ACTIONS,
      "/api/integrations": [member("not_connected")],
      [`POST ${URL_DETAIL}/test`]: {
        outcome: "not_connected",
        detail: "Connect your Linear account to use it.",
        action_count: 0,
      },
      "/api/admin/integrations": [],
    });
    const u = user();
    open();
    await screen.findByRole("button", { name: myCopy.connect });

    await u.click(
      screen.getByRole("button", { name: "Test the connection of Linear" })
    );

    await waitFor(() => expect(toastInfo).toHaveBeenCalled());
    const [message, options] = toastInfo.mock.calls[0]!;
    expect(message).toBe("Connect your account to test this integration.");
    // One line: the detail would say the same thing again.
    expect(options?.description).toBeUndefined();
    expect(options?.action?.label).toBe(myCopy.connect);
    // The action reads as words, not a bare "+".
    expect(options?.action?.showLabel).toBe(true);
    expect(toastError).not.toHaveBeenCalled();
  });

  test("an integration with one organization account has no Connect my account", async () => {
    mockFetch({
      [URL_DETAIL]: makeDetail({ auth_mode: "shared", auth_method: "api_key" }),
      "/api/integrations": [
        makeMemberIntegration({ auth_mode: "shared", auth_method: "api_key" }),
      ],
      "/api/admin/integrations": [],
    });
    open();
    await inPanel();
    await screen.findByRole("button", {
      name: "Test the connection of Linear",
    });
    expect(
      screen.queryByRole("button", { name: myCopy.connect })
    ).not.toBeInTheDocument();
  });
});

test("a failed organization sign-in shows the callback's plain words", async () => {
  const toastError = jest.spyOn(toast, "error");
  const popup = {
    close: jest.fn(),
    closed: false,
    opener: window as Window | null,
    location: { href: "about:blank" },
    sessionStorage: { setItem: jest.fn() },
  };
  jest.spyOn(window, "open").mockReturnValue(popup as unknown as Window);
  mockFetch({
    [URL_DETAIL]: makeDetail({
      auth_mode: "shared",
      auth_method: "oauth2",
      organization_status: {
        state: "not_set_up",
        reason: null,
        uses_organization_connection: false,
      },
      setup_reason: "organization_not_connected",
    }),
    "POST /api/integrations/1/oauth/start": {
      authorization_url: "https://auth.example.com/authorize?state=org-1",
    },
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();

  await u.click(
    await view.findByRole("button", {
      name: detailCopy.configuration.organization.connect,
    })
  );
  await waitFor(() =>
    expect(popup.location.href).toBe(
      "https://auth.example.com/authorize?state=org-1"
    )
  );
  const failure =
    "Sign-in failed. Check the client ID and client secret in the sign-in settings.";
  // The callback tab reports the failure to this page.
  act(() => {
    window.dispatchEvent(
      new MessageEvent("message", {
        origin: window.location.origin,
        source: popup as unknown as Window,
        data: {
          type: "onyx:oauth-complete",
          state: "org-1",
          ok: false,
          error: { title: "Sign-in failed", description: failure },
        },
      })
    );
  });

  await waitFor(() => expect(toastError).toHaveBeenCalledWith(failure));
  expect(toastError).not.toHaveBeenCalledWith(
    detailCopy.configuration.organization.failed
  );
});

describe("confirmations", () => {
  const configCopy = detailCopy.configuration;

  test("Disconnect of the organization account asks first", async () => {
    const fetchMock = mockFetch({
      [URL_DETAIL]: makeDetail({
        auth_mode: "shared",
        auth_method: "api_key",
        oauth_client: null,
        credential_fields: [{ key: "api_key", label: "API Key", secret: true }],
        organization_status: {
          state: "connected",
          reason: null,
          uses_organization_connection: true,
        },
      }),
      [`DELETE ${URL_DETAIL}/organization-connection`]: {
        state: "not_set_up",
        reason: null,
      },
      "/api/admin/integrations": [],
    });
    const u = user();
    open("configuration");
    const view = await inPanel();

    await u.click(
      await view.findByRole("button", {
        name: configCopy.organization.disconnect,
      })
    );
    const dialog = await screen.findByRole("dialog");
    expect(
      within(dialog).getByText(configCopy.organization.confirmDisconnect.title)
    ).toBeInTheDocument();
    expect(
      fetchMock.mock.calls.some(([, init]) => init?.method === "DELETE")
    ).toBe(false);

    await u.click(
      within(dialog).getByRole("button", {
        name: configCopy.organization.disconnect,
      })
    );
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(([, init]) => init?.method === "DELETE")
      ).toBe(true)
    );
  });

  test("a switch to one organization account says what happens", async () => {
    mockFetch({
      [URL_DETAIL]: makeDetail(),
      "/api/admin/integrations": [],
    });
    const u = user();
    open("configuration");
    const view = await inPanel();
    await view.findByRole("combobox", { name: METHOD });
    await chooseSignIn(u, view, "OAuth", "Organization");
    await u.click(view.getByRole("button", { name: "Save the sign-in" }));

    const dialog = await screen.findByRole("dialog");
    expect(
      within(dialog).getByText(
        "Users then act with one organization account. Connect it after you save; until then, no one can use Linear."
      )
    ).toBeInTheDocument();
    expect(within(dialog).queryByText(/Each user must connect/)).toBeNull();
  });

  test("a sign-in change that makes each user connect again asks first", async () => {
    const fetchMock = mockFetch({
      [URL_DETAIL]: makeDetail(),
      [`PATCH ${URL_DETAIL}`]: makeDetail(),
      "/api/admin/integrations": [],
    });
    const u = user();
    open("configuration");
    const view = await inPanel();
    const clientId = await view.findByRole("textbox", {
      name: copy.signIn.oauth.clientId,
    });
    await u.type(clientId, "-2");
    await u.click(view.getByRole("button", { name: "Save the sign-in" }));

    const dialog = await screen.findByRole("dialog");
    expect(
      within(dialog).getByText(configCopy.signIn.confirm.title)
    ).toBeInTheDocument();
    expect(
      within(dialog).getByText(
        "Each user must connect Linear again before they can use it."
      )
    ).toBeInTheDocument();
    expect(
      fetchMock.mock.calls.some(([, init]) => init?.method === "PATCH")
    ).toBe(false);
    await u.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(
      fetchMock.mock.calls.some(([, init]) => init?.method === "PATCH")
    ).toBe(false);

    await u.click(view.getByRole("button", { name: "Save the sign-in" }));
    await u.click(
      await screen.findByRole("button", {
        name: configCopy.signIn.confirm.submit,
      })
    );
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(([, init]) => init?.method === "PATCH")
      ).toBe(true)
    );
  });
});

describe("save errors", () => {
  test("a failed rename with no server reason shows plain words", async () => {
    mockFetch({
      [URL_DETAIL]: makeDetail(),
      [`PATCH ${URL_DETAIL}`]: new Response("Internal Server Error", {
        status: 500,
      }),
      "/api/admin/integrations": [],
    });
    const u = user();
    open();
    await screen.findByRole("heading", { name: "Linear" });
    await renameInTitle(u, "Linear 2");
    expect(
      await within(screen.getByLabelText("admin-page-title")).findByRole(
        "alert"
      )
    ).toHaveTextContent(detailCopy.configuration.saveFailed);
  });

  test("a rename that the network drops shows plain words", async () => {
    mockFetch({
      [URL_DETAIL]: makeDetail(),
      [`PATCH ${URL_DETAIL}`]: () => {
        throw new TypeError("Failed to fetch");
      },
      "/api/admin/integrations": [],
    });
    const u = user();
    open();
    await screen.findByRole("heading", { name: "Linear" });
    await renameInTitle(u, "Linear 2");
    expect(
      await within(screen.getByLabelText("admin-page-title")).findByRole(
        "alert"
      )
    ).toHaveTextContent(detailCopy.configuration.saveFailed);
  });

  test("a failed rename keeps the reason that the server gave", async () => {
    mockFetch({
      [URL_DETAIL]: makeDetail(),
      [`PATCH ${URL_DETAIL}`]: new Response(
        JSON.stringify({ detail: "The name is taken." }),
        { status: 400 }
      ),
      "/api/admin/integrations": [],
    });
    const u = user();
    open();
    await screen.findByRole("heading", { name: "Linear" });
    await renameInTitle(u, "Linear 2");
    expect(
      await within(screen.getByLabelText("admin-page-title")).findByRole(
        "alert"
      )
    ).toHaveTextContent("The name is taken.");
  });
});

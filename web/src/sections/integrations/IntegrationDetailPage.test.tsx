import { PointerEventsCheckLevel } from "@testing-library/user-event";
import {
  act,
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import IntegrationAccessSection from "@/sections/integrations/IntegrationAccessSection";
import IntegrationDetailPage from "@/sections/integrations/IntegrationDetailPage";
import messages from "@/i18n/messages/en.json";
import { toast } from "@opal/layouts";
import {
  makeAction,
  makeDetail,
  mockFetch,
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

/** The tabs stay mounted, so query only the open one. */
async function inPanel() {
  await waitFor(() => activePanel());
  return within(activePanel());
}

/** A sign-in change of an individual sign-in asks first; this confirms. */
async function confirmSignInChange(u: ReturnType<typeof user>) {
  const confirm = screen.queryByRole("button", {
    name: detailCopy.configuration.signIn.confirm.submit,
  });
  if (confirm) await u.click(confirm);
}

beforeEach(() => {
  mockGlobalHolder = false;
  mockGroups = [];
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

test("says when the integration does not exist", async () => {
  mockFetch({
    [URL_DETAIL]: new Response(JSON.stringify({ detail: "missing" }), {
      status: 404,
    }),
  });
  open();
  expect(await screen.findByText(detailCopy.notFound)).toBeInTheDocument();
});

test("shows the overview with no on/off switch", async () => {
  mockFetch({ [URL_DETAIL]: makeDetail({ can_manage: false }) });
  open();
  const view = await inPanel();
  expect(await view.findByText("Manage issues")).toBeInTheDocument();
  expect(view.getByText("Each user (OAuth)")).toBeInTheDocument();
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
  await u.click(view.getByRole("button", { name: copy.access.save }));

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
  await u.click(view.getByRole("button", { name: copy.access.save }));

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
  await u.click(view.getByRole("button", { name: copy.access.save }));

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
  await u.click(screen.getByRole("button", { name: copy.access.save }));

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
  await u.click(screen.getByRole("button", { name: copy.access.save }));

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
  await u.click(screen.getByRole("button", { name: copy.access.save }));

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
  await u.click(screen.getByRole("button", { name: copy.access.save }));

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
  await u.click(screen.getByRole("button", { name: copy.access.save }));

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

test("the overview sums up the access, and Edit access opens Configuration", async () => {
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
    view.queryByRole("button", { name: copy.access.save })
  ).not.toBeInTheDocument();

  await u.click(view.getByRole("button", { name: copy.access.edit }));
  expect(window.location.search).toBe("?tab=configuration");
  expect(
    (await inPanel()).getByRole("combobox", { name: "Access of Linear" })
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

test("Configuration sections have names and no visible titles", async () => {
  mockFetch({ [URL_DETAIL]: makeDetail(), [USERS]: [] });
  open("configuration");
  const view = await inPanel();
  expect(
    await view.findByRole("region", { name: copy.access.title })
  ).toBeInTheDocument();
  // Access shows once: the label of its access field, not a card title.
  expect(view.getAllByText(copy.access.title)).toHaveLength(1);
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
    within(access).queryByRole("button", { name: copy.access.save })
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

test("the header test button reads Test Connection", async () => {
  mockFetch({ [URL_DETAIL]: makeDetail() });
  open();
  expect(
    await screen.findByRole("button", { name: "Test the connection of Linear" })
  ).toHaveTextContent(detailCopy.testConnection);
});

test("an integration that is off has Delete and no Turn on", async () => {
  mockFetch({ [URL_DETAIL]: makeDetail({ state: "off" }) });
  open();
  expect(await screen.findByRole("button", { name: "Delete" })).toBeEnabled();
  expect(screen.queryByText("Turn on")).not.toBeInTheDocument();
});

test("the header has no access badge: the Overview's access shows it", async () => {
  mockFetch({ [URL_DETAIL]: makeDetail({ state: "required" }) });
  open();
  await screen.findByRole("button", { name: "Delete" });
  expect(
    screen.queryByText("Required", { selector: "[data-opal-content-title]" })
  ).not.toBeInTheDocument();
});

test("shows Needs setup in the header and what the setup needs in the overview", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({
      setup_reason: "missing_client",
    }),
  });
  open();
  expect(
    await screen.findByText("Needs setup", {
      selector: "[data-opal-content-title]",
    })
  ).toBeInTheDocument();
  const view = await inPanel();
  expect(
    view.getByText("Add the OAuth client ID and secret.")
  ).toBeInTheDocument();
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

  expect(await view.findByText(copy.access.needsSetup)).toBeInTheDocument();
  await u.click(
    await view.findByRole("button", { name: "Remove bo@example.com" })
  );
  await u.click(view.getByRole("combobox", { name: "Access of Linear" }));
  await u.click(screen.getByRole("option", { name: /^Available/ }));
  await u.click(view.getByRole("button", { name: /^Sales · / }));
  await u.click(screen.getByRole("option", { name: /^Restricted/ }));
  await u.click(view.getByRole("button", { name: copy.access.save }));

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

test.each([
  ["missing_client", null, true],
  [
    "organization_not_connected",
    {
      state: "not_set_up",
      reason: null,
      uses_organization_connection: false,
    } as const,
    true,
  ],
  [
    "organization_not_connected",
    {
      state: "needs_reconnect",
      reason: null,
      uses_organization_connection: false,
    } as const,
    false,
  ],
  ["needs_own_client", null, false],
] as const)(
  "with setup reason %s and organization status %o, the access says that setup limits it: %s",
  async (setupReason, organizationStatus, limited) => {
    const fetchMock = mockFetch({ [USERS]: [] });
    render(
      <IntegrationAccessSection
        integration={makeDetail({
          setup_reason: setupReason,
          organization_status: organizationStatus,
        })}
      />
    );
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    if (limited)
      expect(screen.getByText(copy.access.needsSetup)).toBeInTheDocument();
    else
      expect(
        screen.queryByText(copy.access.needsSetup)
      ).not.toBeInTheDocument();
  }
);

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
  const remove = screen.getByRole("button", { name: "Delete" });
  // An icon button: the trash icon, with the label in the tooltip.
  expect(remove).toHaveTextContent("");
  expect(remove.querySelector("svg")).not.toBeNull();
  await u.hover(remove);
  expect(await screen.findByRole("tooltip")).toHaveTextContent("Delete");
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

test("saves the sign-in settings", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail(),
    [`PATCH ${URL_DETAIL}`]: makeDetail(),
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const scopes = await view.findByRole("textbox", {
    name: copy.signIn.oauth.scopes.title,
  });
  expect(
    view.getByRole("textbox", { name: copy.signIn.oauth.clientId })
  ).toHaveValue("client-1");
  expect(
    view.getByPlaceholderText(copy.signIn.oauth.clientSecretSaved)
  ).toBeInTheDocument();
  // A stored client without a method shows the request body.
  expect(
    view.getByRole("combobox", {
      name: copy.signIn.oauth.clientAuthentication.title,
    })
  ).toHaveValue(copy.signIn.oauth.clientAuthentication.body);
  await u.clear(scopes);
  await u.type(scopes, "read write");
  await u.click(
    view.getByRole("switch", {
      name: detailCopy.configuration.alwaysAllow.title,
    })
  );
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
        scopes: ["read", "write"],
        additional_params: null,
        pkce: null,
        token_endpoint_auth_method: "client_secret_post",
        client_id: "client-1",
        client_secret: null,
      },
      users_can_save_always_allow: false,
    })
  );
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

test("renames the integration, and the header and the member list show the new name", async () => {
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
  window.history.replaceState(
    null,
    "",
    "/admin/integrations/1?tab=configuration"
  );
  render(
    <>
      <IntegrationDetailPage integrationId={1} />
      <MemberNames />
    </>
  );
  const members = screen.getByRole("list", { name: "Member integrations" });
  expect(await within(members).findByText("Linear")).toBeInTheDocument();
  const view = await inPanel();
  const field = await view.findByRole("textbox", { name: copy.add.name.title });
  expect(field).toHaveValue("Linear");
  await u.clear(field);
  await u.type(field, "Linear Issues");
  await u.click(view.getByRole("button", { name: "Save the name" }));

  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toEqual({
      name: "Linear Issues",
    })
  );
  expect(await within(members).findByText("Linear Issues")).toBeInTheDocument();
  await waitFor(() =>
    expect(
      screen
        .getAllByText("Linear Issues")
        .some((element) => !members.contains(element))
    ).toBe(true)
  );
});

test("an empty name blocks Save", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail(),
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  await u.clear(
    await view.findByRole("textbox", { name: copy.add.name.title })
  );
  await u.click(view.getByRole("button", { name: "Save the name" }));

  expect(await view.findByText(copy.add.name.required)).toBeVisible();
  expect(
    fetchMock.mock.calls.some(([, init]) => init?.method === "PATCH")
  ).toBe(false);
});

test("the name Save waits for a change and says what it saved", async () => {
  const toastSuccess = jest.spyOn(toast, "success");
  mockFetch({
    [URL_DETAIL]: makeDetail(),
    [`PATCH ${URL_DETAIL}`]: makeDetail({ name: "Linear 2" }),
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const save = view.getByRole("button", { name: "Save the name" });
  expect(save).toBeDisabled();

  await u.type(
    await view.findByRole("textbox", { name: copy.add.name.title }),
    " 2"
  );
  expect(save).toBeEnabled();
  await u.click(save);

  await waitFor(() =>
    expect(toastSuccess).toHaveBeenCalledWith("Saved the name.")
  );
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
  open("configuration");
  const view = await inPanel();
  expect(
    await view.findByRole("radio", { name: "Onyx login" })
  ).toBeInTheDocument();
});

test("a saved Onyx login stays a choice until another method is picked", async () => {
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
  const onyxLogin = await view.findByRole("radio", { name: "Onyx login" });
  expect(onyxLogin).toHaveAttribute("aria-checked", "true");

  // A saved Onyx login stays a choice; once the admin picks another method,
  // only an organization-wide manager is offered it again.
  await u.click(view.getByRole("radio", { name: "OAuth, each user signs in" }));
  await u.click(
    view.getByRole("radio", {
      name: "OAuth, one account for the organization",
    })
  );
  expect(
    view.queryByRole("radio", { name: "Onyx login" })
  ).not.toBeInTheDocument();
  expect(
    view.getByRole("radio", {
      name: "OAuth, one account for the organization",
    })
  ).toHaveAttribute("aria-checked", "true");
});

test("sends a changed server URL with the configuration", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({ auth_mode: "none", auth_method: null }),
    [`PATCH ${URL_DETAIL}`]: makeDetail(),
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const url = await view.findByRole("textbox", {
    name: detailCopy.configuration.connection.serverUrl,
  });
  await u.clear(url);
  await u.type(url, "https://mcp.linear.app/v2");
  await u.click(view.getByRole("button", { name: "Save the connection" }));
  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toMatchObject({
      config: {
        shape: "mcp_server",
        server_url: "https://mcp.linear.app/v2",
        transport: "STREAMABLE_HTTP",
      },
    })
  );
});

test("a new server URL asks first when each user must connect again", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail({
      auth_mode: "individual",
      auth_method: "oauth2",
    }),
    [`PATCH ${URL_DETAIL}`]: makeDetail(),
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const url = await view.findByRole("textbox", {
    name: detailCopy.configuration.connection.serverUrl,
  });
  await u.clear(url);
  await u.type(url, "https://mcp.linear.app/v2");
  await u.click(view.getByRole("button", { name: "Save the connection" }));

  expect(
    await screen.findByText(detailCopy.configuration.connection.confirm.title)
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      "Each user must connect Linear again before they can use it."
    )
  ).toBeInTheDocument();
  expect(() => requestBody(fetchMock, "PATCH", URL_DETAIL)).toThrow();

  await u.click(
    screen.getByRole("button", {
      name: detailCopy.configuration.connection.confirm.submit,
    })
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
  open("configuration");
  const view = await inPanel();
  const pathInput = await view.findByRole("textbox", {
    name: "Path for endpoint 1",
  });
  const nameInput = view.getByRole("textbox", {
    name: "Name for endpoint 1",
  });
  expect(pathInput).toHaveValue("/reports");
  expect(nameInput).toHaveValue("List reports");
  const save = view.getByRole("button", {
    name: "Save the connection",
  });

  await u.clear(nameInput);
  await u.type(nameInput, "List all reports");
  await u.type(
    view.getByRole("textbox", { name: copy.add.rest.baseUrl.title }),
    "/"
  );
  await u.click(save);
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
  await u.click(save);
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
    open("configuration");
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
    await u.click(view.getByRole("button", { name: "Save the connection" }));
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
  open("configuration");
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
    "POST /api/integrations/openapi": OPENAPI_VIEW,
  });
  const big = new File(["x"], "openapi.json");
  Object.defineProperty(big, "size", { value: 5 * 1024 * 1024 + 1 });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const input = await waitFor(() => {
    const found =
      activePanel().querySelector<HTMLInputElement>('input[type="file"]');
    if (!found) throw new Error("No file input");
    return found;
  });
  await u.upload(input, big);
  expect(await view.findByText(copy.add.api.tooLarge)).toBeInTheDocument();
  const save = view.getByRole("button", {
    name: "Save the connection",
  });
  expect(save).toBeDisabled();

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
  expect(save).toBeEnabled();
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
  open("configuration");
  const view = await inPanel();
  const save = await view.findByRole("button", {
    name: "Save the connection",
  });
  const input =
    activePanel().querySelector<HTMLInputElement>('input[type="file"]');
  if (!input) throw new Error("No file input");
  await u.upload(input, big);
  expect(await view.findByText(copy.add.api.tooLarge)).toBeInTheDocument();
  expect(save).toBeDisabled();

  await u.click(view.getByRole("button", { name: copy.add.api.upload.remove }));

  expect(view.queryByText(copy.add.api.tooLarge)).not.toBeInTheDocument();
  expect(save).toBeEnabled();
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
  open("configuration");
  const view = await inPanel();
  const save = await view.findByRole("button", {
    name: "Save the connection",
  });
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
  expect(save).toBeDisabled();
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
    open("configuration");
    const view = await inPanel();
    const save = await view.findByRole("button", {
      name: "Save the connection",
    });
    const input =
      activePanel().querySelector<HTMLInputElement>('input[type="file"]');
    if (!input) throw new Error("No file input");
    await u.upload(input, new File(unreadable ? ["{}"] : [], "openapi.json"));

    expect(
      await view.findByText(copy.add.rest.import.failed)
    ).toBeInTheDocument();
    expect(save).toBeDisabled();

    await u.click(
      view.getByRole("button", { name: copy.add.api.upload.remove })
    );
    expect(
      view.queryByText(copy.add.rest.import.failed)
    ).not.toBeInTheDocument();
    expect(save).toBeEnabled();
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
  open("configuration");
  const view = await inPanel();
  const save = await view.findByRole("button", {
    name: "Save the connection",
  });
  const baseUrl = view.getByRole("textbox", {
    name: copy.add.rest.baseUrl.title,
  });
  await u.clear(baseUrl);
  await u.type(baseUrl, "https://new.example.com");
  expect(save).toBeEnabled();

  const specUrl = view.getByRole("textbox", { name: copy.add.rest.import.url });
  await u.type(specUrl, "https://new.example.com/openapi.json");
  await u.click(
    view.getByRole("button", { name: copy.add.rest.import.submit })
  );

  expect(await view.findByText("Could not fetch the spec")).toBeInTheDocument();
  expect(save).toBeDisabled();

  await u.clear(specUrl);
  expect(view.queryByText("Could not fetch the spec")).not.toBeInTheDocument();
  expect(save).toBeEnabled();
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
  open("configuration");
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
  open("configuration");
  const view = await inPanel();
  const baseUrl = await view.findByRole("textbox", {
    name: copy.add.rest.baseUrl.title,
  });
  await u.clear(baseUrl);
  await u.type(baseUrl, "https://staging.example.com");
  await u.click(view.getByRole("button", { name: "Save the connection" }));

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
  open("configuration");
  const view = await inPanel();
  const baseUrl = await view.findByRole("textbox", {
    name: copy.add.rest.baseUrl.title,
  });
  await u.clear(baseUrl);
  await u.type(baseUrl, "reports.example.com");
  await u.click(view.getByRole("button", { name: "Save the connection" }));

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
  open("configuration");
  const view = await inPanel();
  await u.click(await view.findByRole("button", { name: "Remove endpoint 1" }));
  await u.click(view.getByRole("button", { name: "Save the connection" }));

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
  open("configuration");
  const view = await inPanel();
  const baseUrl = await view.findByRole("textbox", {
    name: copy.add.rest.baseUrl.title,
  });
  await u.clear(baseUrl);
  await u.type(baseUrl, "https://staging.example.com");
  await u.click(view.getByRole("button", { name: "Save the connection" }));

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
  open("configuration");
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
  open("configuration");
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
    view.getByRole("button", { name: "Save the connection" })
  ).toBeDisabled();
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
  open("configuration");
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
    open("configuration");
    const view = await inPanel();
    await view.findByRole("button", { name: "Save the connection" });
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
  open("configuration");
  const view = await inPanel();
  const save = await view.findByRole("button", {
    name: "Save the connection",
  });
  const input =
    activePanel().querySelector<HTMLInputElement>('input[type="file"]');
  if (!input) throw new Error("No file input");
  await u.upload(input, big);

  expect(await view.findByText(copy.add.api.tooLarge)).toBeInTheDocument();
  expect(save).toBeDisabled();

  await u.type(
    view.getByRole("textbox", { name: copy.add.graphql.schema.title }),
    " "
  );
  await waitFor(() => expect(save).toBeEnabled());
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
  open("configuration");
  const view = await inPanel();
  const save = await view.findByRole("button", {
    name: "Save the connection",
  });
  const input =
    activePanel().querySelector<HTMLInputElement>('input[type="file"]');
  if (!input) throw new Error("No file input");
  await u.upload(input, big);
  expect(await view.findByText(copy.add.api.tooLarge)).toBeInTheDocument();
  expect(save).toBeDisabled();

  await u.click(view.getByRole("button", { name: copy.add.api.upload.remove }));

  expect(view.queryByText(copy.add.api.tooLarge)).not.toBeInTheDocument();
  expect(save).toBeEnabled();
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
  open("configuration");
  const view = await inPanel();
  const save = await view.findByRole("button", {
    name: "Save the connection",
  });
  const input =
    activePanel().querySelector<HTMLInputElement>('input[type="file"]');
  if (!input) throw new Error("No file input");
  await u.upload(input, new File([], "schema.graphql"));

  expect(
    await view.findByText(copy.add.graphql.schema.required)
  ).toBeInTheDocument();
  expect(save).toBeDisabled();

  await u.click(view.getByRole("button", { name: "Clear file" }));
  await waitFor(() => expect(save).toBeEnabled());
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
  open("configuration");
  const view = await inPanel();
  const save = await view.findByRole("button", {
    name: "Save the connection",
  });
  const input =
    activePanel().querySelector<HTMLInputElement>('input[type="file"]');
  if (!input) throw new Error("No file input");
  await u.upload(input, new File(["type Query { a: Int }"], "schema.graphql"));

  expect(
    await view.findByText(copy.add.graphql.schema.required)
  ).toBeInTheDocument();
  expect(save).toBeDisabled();

  await u.type(
    view.getByRole("textbox", { name: copy.add.graphql.endpointUrl.title }),
    "/v2"
  );
  expect(view.getByText(copy.add.graphql.schema.required)).toBeInTheDocument();
  expect(save).toBeDisabled();

  await u.click(view.getByRole("button", { name: copy.add.api.upload.remove }));
  expect(
    view.queryByText(copy.add.graphql.schema.required)
  ).not.toBeInTheDocument();
  expect(save).toBeEnabled();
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
  open("configuration");
  const view = await inPanel();
  const save = await view.findByRole("button", {
    name: "Save the connection",
  });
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
  expect(save).toBeEnabled();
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
  open("configuration");
  const view = await inPanel();
  const save = await view.findByRole("button", {
    name: "Save the connection",
  });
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
  expect(save).toBeDisabled();

  await u.type(endpoint, "2");
  expect(view.queryByText("Could not load the schema")).not.toBeInTheDocument();
  expect(save).toBeEnabled();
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
  open("configuration");
  const view = await inPanel();
  await view.findByRole("button", { name: "Save the connection" });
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
  open("configuration");
  const view = await inPanel();
  const save = await view.findByRole("button", {
    name: "Save the connection",
  });
  await u.type(
    view.getByRole("textbox", { name: copy.add.rest.import.url }),
    "https://reports.example.com/openapi.json"
  );
  await u.click(
    view.getByRole("button", { name: copy.add.rest.import.submit })
  );
  await waitFor(() => expect(save).toBeDisabled());

  finishImport(OPENAPI_VIEW);
  await waitFor(() => expect(save).toBeEnabled());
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
  open("configuration");
  const view = await inPanel();
  const save = await view.findByRole("button", {
    name: "Save the connection",
  });
  const input =
    activePanel().querySelector<HTMLInputElement>('input[type="file"]');
  if (!input) throw new Error("No file input");
  await u.upload(input, new File(["ignored"], "schema.graphql"));
  await waitFor(() => expect(save).toBeDisabled());

  act(() => finishRead());
  await waitFor(() => expect(save).toBeEnabled());
  expect(
    view.getByRole("textbox", { name: copy.add.graphql.schema.title })
  ).toHaveValue("type Query { b: Int }");
});

test("connects the organization account with an API key", async () => {
  const shared = makeDetail({
    auth_mode: "shared",
    auth_method: "api_key",
    oauth_client: null,
    header_template: { Authorization: "Bearer {api_key}" },
    credential_fields: [{ key: "api_key", label: "API Key", secret: true }],
    organization_status: {
      state: "not_set_up",
      reason: null,
      uses_organization_connection: false,
    },
    setup_reason: "organization_not_connected",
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
  const key = await view.findByLabelText("API Key");
  expect(view.getByText("Not connected")).toBeInTheDocument();
  expect(
    view.getByText("Connect the organization account.")
  ).toBeInTheDocument();
  await u.type(key, "secret-1");
  await u.click(
    view.getByRole("button", {
      name: detailCopy.configuration.organization.connect,
    })
  );
  await waitFor(() =>
    expect(
      requestBody(fetchMock, "PUT", `${URL_DETAIL}/organization-connection`)
    ).toEqual({ fields: { api_key: "secret-1" } })
  );
});

test("a new header for the same key keeps the unsaved organization key", async () => {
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
    })
  );
  await waitFor(() =>
    expect(view.getByLabelText("API Key")).toHaveValue("secret-1")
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
  const view = await inPanel();
  await u.type(await view.findByLabelText("API Key"), "secret-1");
  const name = view.getByRole("textbox", { name: copy.add.name.title });
  await u.clear(name);
  await u.type(name, "Linear Issues");
  // Another admin moves the integration to another server.
  current = withServer("https://b.example.com/mcp");
  await u.click(view.getByRole("button", { name: "Save the name" }));

  await waitFor(() =>
    expect(
      view.getByRole("textbox", {
        name: detailCopy.configuration.connection.serverUrl,
      })
    ).toHaveValue("https://b.example.com/mcp")
  );
  expect(view.getByLabelText("API Key")).toHaveValue("");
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
      has_client_secret: true,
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
  expect(
    await view.findByText(copy.signIn.clientCredentials.description)
  ).toBeInTheDocument();
  expect(view.getByText("Connected")).toBeInTheDocument();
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
  const save = view.getByRole("button", {
    name: "Save the sign-in",
  });
  await u.click(save);
  await confirmSignInChange(u);
  // The save replaces the sign-in card.
  await waitFor(() =>
    expect(view.getByLabelText(copy.signIn.oauth.clientSecret)).toHaveValue("")
  );

  await u.click(view.getByRole("button", { name: "Save the sign-in" }));

  await confirmSignInChange(u);
  await waitFor(() => expect(patchBodies(fetchMock)).toHaveLength(2));
  expect(patchBodies(fetchMock)[1]).toEqual({
    users_can_save_always_allow: true,
  });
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
  open("configuration");
  const view = await inPanel();
  const nameInput = await view.findByRole("textbox", {
    name: "Name for endpoint 1",
  });
  await u.clear(nameInput);
  await u.type(nameInput, "List all reports");
  const save = view.getByRole("button", {
    name: "Save the connection",
  });
  await u.click(save);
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
  // the next save has nothing to send.
  await u.click(save);
  await confirmSignInChange(u);
  expect(patchBodies(fetchMock)).toHaveLength(1);
});

test("sends only Always allow when the sign-in did not change", async () => {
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
  await u.click(
    await view.findByRole("switch", {
      name: detailCopy.configuration.alwaysAllow.title,
    })
  );
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);
  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toEqual({
      users_can_save_always_allow: false,
    })
  );
});

test("keeps the other headers and the OAuth options in a sign-in change", async () => {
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
  const scopes = await view.findByRole("textbox", {
    name: copy.signIn.oauth.scopes.title,
  });
  expect(
    view.getByRole("combobox", {
      name: copy.signIn.oauth.clientAuthentication.title,
    })
  ).toHaveValue(copy.signIn.oauth.clientAuthentication.basic);
  await u.type(scopes, " write");
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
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

test("a change from HTTP Basic to Request body saves with no reconnect warning", async () => {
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
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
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

test("an MCP server shows Scopes only for a manual OAuth client", async () => {
  mockFetch({
    [URL_DETAIL]: makeDetail({
      oauth_client: {
        ...makeDetail().oauth_client!,
        provider_mode: "discovery",
        authorization_url: "",
        token_url: "",
        scopes: null,
        client_id: null,
        has_client_secret: false,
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
  expect(
    view.queryByRole("textbox", { name: copy.signIn.oauth.scopes.title })
  ).not.toBeInTheDocument();

  await u.click(providerMode);
  await u.click(
    screen.getByRole("option", { name: copy.signIn.oauth.providerMode.manual })
  );
  expect(
    view.getByRole("textbox", { name: copy.signIn.oauth.scopes.title })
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
      has_client_secret: clientId !== null,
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

  const ownClient = await view.findByRole("switch", {
    name: catalogCopy.ownClient.title,
  });
  expect(ownClient).not.toBeChecked();
  expect(view.queryByLabelText(catalogCopy.client.id)).not.toBeInTheDocument();
  expect(
    view.queryByText(copy.signIn.oauth.providerMode.title)
  ).not.toBeInTheDocument();
  expect(
    view.queryByLabelText(copy.signIn.oauth.scopes.title)
  ).not.toBeInTheDocument();
  expect(
    view.queryByRole("radio", { name: "No sign-in" })
  ).not.toBeInTheDocument();

  await u.click(ownClient);
  const save = view.getByRole("button", {
    name: "Save the sign-in",
  });
  await u.click(save);
  await confirmSignInChange(u);
  expect(
    await view.findByText(catalogCopy.client.required)
  ).toBeInTheDocument();
  expect(patchBodies(fetchMock)).toHaveLength(0);

  await u.type(view.getByLabelText(catalogCopy.client.id), "own-id");
  await u.type(view.getByLabelText(catalogCopy.client.secret), "own-secret");
  // The own client makes Drive available, and the admin selects it.
  await u.click(view.getByRole("button", { name: /1 app/ }));
  const drive = view.getByRole("checkbox", { name: "Drive" });
  expect(drive).not.toBeChecked();
  await u.click(drive);
  await u.click(save);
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
    await view.findByLabelText(copy.catalog.client.secret),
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
  const ownClient = await view.findByRole("switch", {
    name: copy.catalog.ownClient.title,
  });
  expect(ownClient).toBeChecked();

  await u.click(ownClient);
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

  await u.click(
    await view.findByRole("switch", { name: copy.catalog.ownClient.title })
  );
  await u.type(view.getByLabelText(copy.catalog.client.id), "own-id");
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
  const ownClient = view.getByRole("switch", {
    name: copy.catalog.ownClient.title,
  });
  await u.click(ownClient);
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);
  await waitFor(() => expect(patchBodies(fetchMock)).toHaveLength(1));

  // The saved sign-in replaces the card, so find its switch again.
  const savedSwitch = () =>
    view.getByRole("switch", { name: copy.catalog.ownClient.title });
  await waitFor(() => expect(savedSwitch()).not.toBeChecked());
  await u.click(savedSwitch());
  expect(savedSwitch()).toBeChecked();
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

  const save = view.getByRole("button", { name: "Save the apps" });
  await u.click(await view.findByRole("button", { name: /1 app/ }));
  expect(save).toBeDisabled();
  await u.click(view.getByRole("checkbox", { name: "Drive" }));
  expect(view.getByRole("button", { name: /2 apps/ })).toBeInTheDocument();
  await u.click(save);

  await waitFor(() => expect(patchBodies(fetchMock)).toHaveLength(1));
  expect(patchBodies(fetchMock)[0]).toMatchObject({
    config: {
      catalog_key: "google_workspace",
      products: [{ key: "drive", enabled: true }],
    },
  });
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

  await u.click(
    await view.findByRole("switch", { name: copy.catalog.ownClient.title })
  );
  await u.type(view.getByLabelText(copy.catalog.client.id), "own-id");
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

  await u.click(
    await view.findByRole("switch", { name: copy.catalog.ownClient.title })
  );
  const saveSignIn = view.getByRole("button", { name: "Save the sign-in" });
  await u.click(saveSignIn);
  expect(
    await view.findByText(copy.catalog.products.required)
  ).toBeInTheDocument();
  expect(patchBodies(fetchMock)).toHaveLength(0);

  await u.click(view.getByRole("button", { name: /0 apps/ }));
  await u.click(view.getByRole("checkbox", { name: "Gmail" }));
  await u.click(saveSignIn);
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

  const clientId = await view.findByLabelText(catalogCopy.client.id);
  expect(clientId).toHaveValue("client-1");
  expect(
    view.queryByRole("switch", { name: catalogCopy.ownClient.title })
  ).not.toBeInTheDocument();
  expect(view.getByText(catalogCopy.steps.redirectUri)).toBeInTheDocument();
  await u.type(view.getByLabelText(catalogCopy.client.secret), "secret-2");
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

  const clientId = await view.findByLabelText(catalogCopy.client.id);
  expect(
    view.queryByRole("switch", { name: catalogCopy.ownClient.title })
  ).not.toBeInTheDocument();
  await u.type(clientId, "own-id");
  await u.type(view.getByLabelText(catalogCopy.client.secret), "own-secret");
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
  await u.click(
    await view.findByRole("switch", {
      name: detailCopy.configuration.alwaysAllow.title,
    })
  );
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);

  await waitFor(() => expect(patchBodies(fetchMock)).toHaveLength(1));
  expect(patchBodies(fetchMock)[0]).toMatchObject({
    users_can_save_always_allow: false,
  });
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
  await u.click(
    await view.findByRole("switch", { name: copy.catalog.ownClient.title })
  );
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
test("a card save keeps the drafts of the other cards", async () => {
  const fetchMock = mockFetch({
    [URL_DETAIL]: makeDetail(),
    [`PATCH ${URL_DETAIL}`]: makeDetail({ name: "Linear Issues" }),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const url = await view.findByRole("textbox", {
    name: detailCopy.configuration.connection.serverUrl,
  });
  await u.clear(url);
  await u.type(url, "https://mcp.linear.app/v2");
  await u.type(
    view.getByRole("textbox", { name: copy.signIn.oauth.scopes.title }),
    " write"
  );
  const name = view.getByRole("textbox", { name: copy.add.name.title });
  await u.clear(name);
  await u.type(name, "Linear Issues");
  await u.click(view.getByRole("button", { name: "Save the name" }));

  await waitFor(() =>
    expect(patchBodies(fetchMock)).toEqual([{ name: "Linear Issues" }])
  );
  await waitFor(() =>
    expect(
      view.getByRole("textbox", {
        name: detailCopy.configuration.connection.serverUrl,
      })
    ).toHaveValue("https://mcp.linear.app/v2")
  );
  expect(
    view.getByRole("textbox", { name: copy.signIn.oauth.scopes.title })
  ).toHaveValue("read write");
});

test("keeps a configuration draft across a tab switch", async () => {
  mockFetch({ [URL_DETAIL]: makeDetail(), [URL_ACTIONS]: NO_ACTIONS });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const scopes = await view.findByRole("textbox", {
    name: copy.signIn.oauth.scopes.title,
  });
  await u.type(scopes, " write");
  await u.click(screen.getByRole("tab", { name: detailCopy.tabs.overview }));
  await u.click(
    screen.getByRole("tab", { name: detailCopy.tabs.configuration })
  );
  expect(
    (await inPanel()).getByRole("textbox", {
      name: copy.signIn.oauth.scopes.title,
    })
  ).toHaveValue("read write");
});

test("edits and clears the description on Overview when manageable", async () => {
  const detailCopyCommon = messages.customize.detail;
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
    "/api/admin/integrations": () => [stored],
    "/api/integrations": () => [],
  });
  const u = user();
  open();
  const view = await inPanel();
  expect(await view.findByText("Manage issues")).toBeInTheDocument();

  await u.click(
    view.getByRole("button", { name: detailCopyCommon.editDescription })
  );
  const input = view.getByRole("textbox", {
    name: detailCopyCommon.description,
  });
  expect(input).toHaveValue("Manage issues");
  await u.clear(input);
  await u.type(input, "Track engineering bugs");
  await u.click(view.getByRole("button", { name: detailCopyCommon.save }));

  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toEqual({
      description: "Track engineering bugs",
    })
  );
  expect(await view.findByText("Track engineering bugs")).toBeInTheDocument();

  // Clearing the description sends null and shows the Add description button.
  await u.click(
    view.getByRole("button", { name: detailCopyCommon.editDescription })
  );
  await u.clear(
    view.getByRole("textbox", { name: detailCopyCommon.description })
  );
  await u.click(view.getByRole("button", { name: detailCopyCommon.save }));
  await waitFor(() =>
    expect(
      view.getByRole("button", { name: detailCopyCommon.addDescription })
    ).toBeInTheDocument()
  );
  expect(view.getByText(detailCopyCommon.noDescription)).toBeInTheDocument();
});

test("hides description editing on Overview when read-only", async () => {
  const detailCopyCommon = messages.customize.detail;
  mockFetch({ [URL_DETAIL]: makeDetail({ can_manage: false }) });
  open();
  const view = await inPanel();
  expect(await view.findByText("Manage issues")).toBeInTheDocument();
  expect(
    view.queryByRole("button", { name: detailCopyCommon.editDescription })
  ).not.toBeInTheDocument();
  expect(
    view.queryByRole("button", { name: detailCopyCommon.addDescription })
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
  const view = await inPanel();
  const name = await view.findByRole("textbox", { name: copy.add.name.title });
  await u.clear(name);
  await u.type(name, "Linear Issues");
  await u.click(view.getByRole("button", { name: "Save the name" }));
  await waitFor(() =>
    expect(view.getByRole("radio", { name: "No sign-in" })).toHaveAttribute(
      "aria-checked",
      "true"
    )
  );
  await u.click(
    view.getByRole("switch", {
      name: detailCopy.configuration.alwaysAllow.title,
    })
  );
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);

  await waitFor(() => expect(patchBodies(fetchMock)).toHaveLength(2));
  expect(patchBodies(fetchMock)[1]).toEqual({
    users_can_save_always_allow: false,
  });
});

test("an always-allow setting that another admin saved replaces a draft with no change", async () => {
  const detail = (allow: boolean) =>
    makeDetail({
      auth_mode: "none",
      auth_method: null,
      oauth_client: null,
      users_can_save_always_allow: allow,
    });
  let reads = 0;
  mockFetch({
    // Another admin turns on the setting after the first read.
    [URL_DETAIL]: () => detail(++reads !== 1),
    [`PATCH ${URL_DETAIL}`]: () => detail(true),
    [URL_ACTIONS]: NO_ACTIONS,
    "/api/admin/integrations": [],
  });
  const u = user();
  open("configuration");
  const view = await inPanel();
  const alwaysAllow = await view.findByRole("switch", {
    name: detailCopy.configuration.alwaysAllow.title,
  });
  expect(alwaysAllow).not.toBeChecked();
  const name = view.getByRole("textbox", { name: copy.add.name.title });
  await u.clear(name);
  await u.type(name, "Linear Issues");
  await u.click(view.getByRole("button", { name: "Save the name" }));

  await waitFor(() => expect(alwaysAllow).toBeChecked());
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
  mockFetch({
    [URL_DETAIL]: shared,
    [`PATCH ${URL_DETAIL}`]: {
      ...shared,
      auth_mode: "none",
      auth_method: null,
      header_template: null,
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
  await u.click(view.getByRole("radio", { name: "No sign-in" }));
  await u.click(view.getByRole("button", { name: "Save the sign-in" }));
  await confirmSignInChange(u);
  await waitFor(() =>
    expect(view.getByRole("radio", { name: "No sign-in" })).toHaveAttribute(
      "aria-checked",
      "true"
    )
  );
  await waitFor(() =>
    expect(view.getByRole("button", { name: "Save the sign-in" })).toBeEnabled()
  );
  await u.click(
    within(
      view.getByRole("radiogroup", { name: copy.signIn.method.title })
    ).getByRole("radio", { name: "API key, one key for everyone" })
  );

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
    // The card is below the fold: Open Configuration goes to it.
    await waitFor(() =>
      expect(document.activeElement).toHaveAttribute(
        "aria-label",
        detailCopy.configuration.organization.title
      )
    );
    expect(Element.prototype.scrollIntoView).toHaveBeenCalled();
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

  test("a refused organization key reads Needs reconnect, with one Reconnect", async () => {
    mockFetch({
      [URL_DETAIL]: orgKey("needs_reconnect"),
      "/api/admin/integrations": [],
    });
    open("configuration");
    const view = await inPanel();

    expect(await screen.findAllByText("Needs reconnect")).not.toHaveLength(0);
    expect(
      view.getByText("The service refused the key. Connect it again.")
    ).toBeInTheDocument();
    expect(view.queryByText("Not connected")).not.toBeInTheDocument();
    expect(
      view.queryByText("The service refused the sign-in. Connect it again.")
    ).not.toBeInTheDocument();
    expect(
      view.getByRole("button", { name: configCopy.organization.reconnect })
    ).toBeInTheDocument();
    expect(
      view.queryByRole("button", { name: configCopy.organization.connect })
    ).not.toBeInTheDocument();
    expect(
      view.queryByRole("button", { name: configCopy.organization.disconnect })
    ).not.toBeInTheDocument();
  });

  test("a not connected organization account says what to do once", async () => {
    mockFetch({
      [URL_DETAIL]: orgKey("not_set_up"),
      "/api/admin/integrations": [],
    });
    open("configuration");
    const view = await inPanel();

    expect(
      await view.findByText("Connect the organization account.")
    ).toBeInTheDocument();
    expect(
      view.queryByText("Connect the account of the organization.")
    ).not.toBeInTheDocument();
  });

  test("a refused organization key shows under the key field", async () => {
    const toastError = jest.spyOn(toast, "error");
    mockFetch({
      [URL_DETAIL]: orgKey("not_set_up"),
      [`PUT ${URL_DETAIL}/organization-connection`]: new Response(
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
    await u.click(
      view.getByRole("button", { name: configCopy.organization.connect })
    );

    expect(await view.findByText(copy.signIn.keyRefused)).toBeInTheDocument();
    expect(toastError).not.toHaveBeenCalled();
  });

  test("a refused organization key does not stay after another sign-in is saved", async () => {
    let current = orgKey("not_set_up");
    mockFetch({
      [URL_DETAIL]: () => current,
      [`PATCH ${URL_DETAIL}`]: () => current,
      [`PUT ${URL_DETAIL}/organization-connection`]: new Response(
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
    await u.click(
      view.getByRole("button", { name: configCopy.organization.connect })
    );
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
    const name = view.getByRole("textbox", { name: copy.add.name.title });
    await u.clear(name);
    await u.type(name, "Linear Issues");
    await u.click(view.getByRole("button", { name: "Save the name" }));

    await waitFor(() =>
      expect(
        view.getByRole("textbox", {
          name: detailCopy.configuration.connection.serverUrl,
        })
      ).toHaveValue("https://b.example.com/mcp")
    );
    expect(view.queryByText(copy.signIn.keyRefused)).not.toBeInTheDocument();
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
    await u.click(connect!);
    await u.type(await screen.findByLabelText("API Key"), "my-key");
    expect(
      screen.getByRole("dialog", {
        description: "Enter your API key. Only you use it.",
      })
    ).toBeInTheDocument();
    await u.click(
      screen.getByRole("button", {
        name: messages.plugins.member.credentials.submit.label,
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

  test("an account that an installed plugin needs has Used by, not Disconnect", async () => {
    mockFetch({
      [URL_DETAIL]: PERSONAL,
      [URL_ACTIONS]: NO_ACTIONS,
      "/api/integrations": [
        { ...member("connected"), used_by_plugins: ["Sales Kit"] },
      ],
      "/api/admin/integrations": [],
    });
    open();

    expect(await screen.findByText("Used by Sales Kit")).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: myCopy.disconnect })
    ).not.toBeInTheDocument();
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

  test("a sign-in change that makes each user connect again asks first", async () => {
    const fetchMock = mockFetch({
      [URL_DETAIL]: makeDetail(),
      [`PATCH ${URL_DETAIL}`]: makeDetail(),
      "/api/admin/integrations": [],
    });
    const u = user();
    open("configuration");
    const view = await inPanel();
    const scopes = await view.findByRole("textbox", {
      name: copy.signIn.oauth.scopes.title,
    });
    await u.type(scopes, " write");
    await u.click(view.getByRole("button", { name: "Save the sign-in" }));

    const dialog = await screen.findByRole("dialog");
    expect(
      within(dialog).getByText(configCopy.signIn.confirm.title)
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

  test("an Always allow change alone saves with no question", async () => {
    const fetchMock = mockFetch({
      [URL_DETAIL]: makeDetail(),
      [`PATCH ${URL_DETAIL}`]: makeDetail(),
      "/api/admin/integrations": [],
    });
    const u = user();
    open("configuration");
    const view = await inPanel();
    await u.click(
      await view.findByRole("switch", {
        name: configCopy.alwaysAllow.title,
      })
    );
    await u.click(view.getByRole("button", { name: "Save the sign-in" }));
    await waitFor(() =>
      expect(requestBody(fetchMock, "PATCH", URL_DETAIL)).toEqual({
        users_can_save_always_allow: false,
      })
    );
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});

describe("save errors", () => {
  test("a failed save with no server reason shows plain words", async () => {
    const toastError = jest.spyOn(toast, "error");
    mockFetch({
      [URL_DETAIL]: makeDetail(),
      [`PATCH ${URL_DETAIL}`]: new Response("Internal Server Error", {
        status: 500,
      }),
      "/api/admin/integrations": [],
    });
    const u = user();
    open("configuration");
    const view = await inPanel();
    const name = await view.findByRole("textbox", {
      name: copy.add.name.title,
    });
    await u.clear(name);
    await u.type(name, "Linear 2");
    await u.click(view.getByRole("button", { name: "Save the name" }));
    await waitFor(() =>
      expect(toastError).toHaveBeenCalledWith(
        detailCopy.configuration.saveFailed
      )
    );
  });

  test("a save that the network drops shows plain words", async () => {
    const toastError = jest.spyOn(toast, "error");
    mockFetch({
      [URL_DETAIL]: makeDetail(),
      [`PATCH ${URL_DETAIL}`]: () => {
        throw new TypeError("Failed to fetch");
      },
      "/api/admin/integrations": [],
    });
    const u = user();
    open("configuration");
    const view = await inPanel();
    const name = await view.findByRole("textbox", {
      name: copy.add.name.title,
    });
    await u.clear(name);
    await u.type(name, "Linear 2");
    await u.click(view.getByRole("button", { name: "Save the name" }));
    await waitFor(() =>
      expect(toastError).toHaveBeenCalledWith(
        detailCopy.configuration.saveFailed
      )
    );
  });

  test("a failed save keeps the reason that the server gave", async () => {
    const toastError = jest.spyOn(toast, "error");
    mockFetch({
      [URL_DETAIL]: makeDetail(),
      [`PATCH ${URL_DETAIL}`]: new Response(
        JSON.stringify({ detail: "The name is taken." }),
        { status: 400 }
      ),
      "/api/admin/integrations": [],
    });
    const u = user();
    open("configuration");
    const view = await inPanel();
    const name = await view.findByRole("textbox", {
      name: copy.add.name.title,
    });
    await u.clear(name);
    await u.type(name, "Linear 2");
    await u.click(view.getByRole("button", { name: "Save the name" }));
    await waitFor(() =>
      expect(toastError).toHaveBeenCalledWith("The name is taken.")
    );
  });
});

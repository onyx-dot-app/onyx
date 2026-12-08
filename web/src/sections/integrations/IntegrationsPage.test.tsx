import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { PointerEventsCheckLevel } from "@testing-library/user-event";
import IntegrationsPage from "@/sections/integrations/IntegrationsPage";
import messages from "@/i18n/messages/en.json";
import {
  makeIntegration,
  mockFetch,
  requestBody,
} from "@tests/setup/integrationTestUtils";
import { makeAccess } from "@tests/setup/memberIntegrationTestUtils";

const copy = messages.admin.integrations;
const kindCopy = messages.customize.integrations.kind;
const mockPush = jest.fn();
const mockReplace = jest.fn();
let mockGlobalHolder = true;
let mockScopedManager = false;
let mockPlayground = false;
const mockProbe = jest.fn();

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  useRouter: () => ({ push: mockPush, replace: mockReplace }),
  usePathname: () => window.location.pathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
}));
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

const linear = makeIntegration();
const reports = makeIntegration({
  id: 2,
  kind: "api",
  shape: "openapi",
  name: "Reports API",
  description: "Weekly reports",
  auth_mode: "shared",
  auth_method: "api_key",
  needs_setup: true,
  setup_reason: "Connect the organization account",
  installation_policy: "NOT_AVAILABLE",
  access: makeAccess({
    installation_policy: "NOT_AVAILABLE",
    owner_email: "owner@example.com",
    shared_with_everyone: false,
    can_manage: true,
  }),
});

function mockList(extra: Parameters<typeof mockFetch>[0] = {}) {
  return mockFetch({
    "/api/admin/integrations": [linear, reports],
    "/api/admin/integrations/requested": [],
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
});
afterEach(() => jest.restoreAllMocks());

const ZENDESK_PRESET = {
  id: "ZENDESK",
  name: "Zendesk",
  auth_methods: ["oauth2"],
  required_org_credential_fields: [],
  setup_steps: [],
  setup_url: null,
  callback_url: null,
  scopes: [],
};

const AIRTABLE = {
  name: "airtable",
  url: "https://mcp.airtable.com/mcp",
  transport: "http",
  plugins: [{ id: "p1", name: "airtable-sync" }],
};

async function uninstallSelected(user: ReturnType<typeof setupUser>) {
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
}

test("the Add menu offers each catalog app that is not added yet", async () => {
  mockList({
    "/api/admin/integrations/presets": [
      ZENDESK_PRESET,
      { ...ZENDESK_PRESET, id: "LINEAR", name: "Linear" },
    ],
    "/api/admin/integrations": [{ ...linear, preset_id: "LINEAR" }, reports],
  });
  const user = setupUser();
  render(<IntegrationsPage />);

  await user.click(await screen.findByRole("button", { name: copy.add.label }));
  await user.click(
    await screen.findByRole("menuitem", { name: copy.add.menu.fromCatalog })
  );
  expect(
    screen.queryByRole("menuitem", { name: "Linear" })
  ).not.toBeInTheDocument();
  await user.click(await screen.findByRole("menuitem", { name: "Zendesk" }));

  await waitFor(() =>
    expect(window.location.pathname + window.location.search).toBe(
      "/admin/integrations/new?preset=ZENDESK"
    )
  );
});

test("a link to a catalog app opens its add form", async () => {
  window.history.replaceState(
    null,
    "",
    "/admin/integrations/new?preset=ZENDESK"
  );
  mockList({ "/api/admin/integrations/presets": [ZENDESK_PRESET] });
  render(<IntegrationsPage />);

  expect(
    await screen.findByRole("heading", { level: 1, name: "Add Zendesk" })
  ).toBeVisible();
});

test("shows each integration with its type, sign-in, install setting and status", async () => {
  mockList();
  render(<IntegrationsPage />);

  const table = await screen.findByRole("table");
  for (const column of Object.values(copy.columns))
    expect(within(table).getByText(column)).toBeInTheDocument();

  const linearRow = within(table).getByText("Linear").closest("tr");
  expect(linearRow).not.toBeNull();
  const row = within(linearRow as HTMLElement);
  expect(row.getByText(kindCopy.mcp_server)).toBeInTheDocument();
  expect(row.queryByText("Each user (OAuth)")).not.toBeInTheDocument();
  expect(
    row.getByRole("button", {
      name: `Install setting of Linear: ${messages.skills.installationPolicy.AVAILABLE.label}`,
    })
  ).toHaveTextContent(messages.skills.installationPolicy.AVAILABLE.label);
  expect(row.queryByText(copy.status.ready)).not.toBeInTheDocument();

  const reportsRow = within(
    within(table).getByText("Reports API").closest("tr") as HTMLElement
  );
  expect(reportsRow.getByText(kindCopy.openapi)).toBeInTheDocument();
  expect(
    reportsRow.getByText("Connect the organization account")
  ).toBeInTheDocument();
  expect(
    reportsRow.queryByText("Owned by owner@example.com")
  ).not.toBeInTheDocument();
  expect(
    reportsRow.getByRole("button", {
      name: `Install setting of Reports API: ${messages.skills.installationPolicy.NOT_AVAILABLE.label}`,
    })
  ).toHaveTextContent(messages.skills.installationPolicy.NOT_AVAILABLE.label);
  expect(reportsRow.getByText(copy.status.needsSetup)).toBeInTheDocument();
});

test("shows the owner when the integration has no description", async () => {
  mockFetch({
    "/api/admin/integrations": [
      { ...reports, description: "", needs_setup: false, setup_reason: null },
    ],
  });
  render(<IntegrationsPage />);

  expect(
    await screen.findByText("Owned by owner@example.com")
  ).toBeInTheDocument();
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
        within(table).queryByText(copy.columns.installation)
      ).not.toBeInTheDocument()
    );
    expect(within(table).getByText(copy.columns.name)).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: copy.filters.api })
    ).toBeInTheDocument();
  } finally {
    window.innerWidth = width;
  }
});

test("on a phone, an integration that is off has an Off badge", async () => {
  const width = window.innerWidth;
  window.innerWidth = 390;
  try {
    mockFetch({
      "/api/admin/integrations": [
        linear,
        makeIntegration({ id: 3, name: "Jira", enabled: false }),
      ],
      "/api/admin/integrations/requested": [],
      "/api/integrations": [],
    });
    render(<IntegrationsPage />);

    const table = await screen.findByRole("table");
    await waitFor(() =>
      expect(
        within(table).queryByText(copy.columns.installation)
      ).not.toBeInTheDocument()
    );
    const jiraRow = within(
      within(table).getByText("Jira").closest("tr") as HTMLElement
    );
    expect(jiraRow.getByText(copy.status.off)).toBeInTheDocument();
    const linearRow = within(
      within(table).getByText("Linear").closest("tr") as HTMLElement
    );
    expect(linearRow.queryByText(copy.status.off)).not.toBeInTheDocument();
  } finally {
    window.innerWidth = width;
  }
});

test("on a wide screen, Off shows only in the availability column", async () => {
  mockFetch({
    "/api/admin/integrations": [
      makeIntegration({ id: 3, name: "Jira", enabled: false }),
    ],
    "/api/admin/integrations/requested": [],
    "/api/integrations": [],
  });
  render(<IntegrationsPage />);

  const table = await screen.findByRole("table");
  const jiraRow = within(
    within(table).getByText("Jira").closest("tr") as HTMLElement
  );
  expect(
    jiraRow.getByRole("button", {
      name: `Install setting of Jira: ${copy.status.off}`,
    })
  ).toBeInTheDocument();
  expect(jiraRow.getAllByText(copy.status.off)).toHaveLength(1);
});

test("an organization-wide action manager changes the install setting", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  const fetchMock = mockList({
    "PUT /api/admin/integrations/1/installation-policy": {
      installation_policy: "REQUIRED",
    },
  });
  render(<IntegrationsPage />);
  await user.click(
    await screen.findByRole("button", {
      name: `Install setting of Linear: ${messages.skills.installationPolicy.AVAILABLE.label}`,
    })
  );
  await user.click(
    screen.getByRole("option", {
      name: new RegExp(messages.skills.installationPolicy.REQUIRED.label),
    })
  );
  await waitFor(() =>
    expect(
      requestBody(
        fetchMock,
        "PUT",
        "/api/admin/integrations/1/installation-policy"
      )
    ).toEqual({ installation_policy: "REQUIRED" })
  );
});

test("a scoped manager turns an integration off but cannot change its install setting", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  mockGlobalHolder = false;
  mockScopedManager = true;
  const fetchMock = mockList({
    "PATCH /api/admin/integrations/1": linear,
  });
  render(<IntegrationsPage />);
  await user.click(
    await screen.findByRole("button", {
      name: `Install setting of Linear: ${messages.skills.installationPolicy.AVAILABLE.label}`,
    })
  );
  expect(
    screen.getByRole("option", {
      name: new RegExp(messages.skills.installationPolicy.REQUIRED.label),
    })
  ).toHaveAttribute("aria-disabled", "true");
  await user.click(
    screen.getByRole("option", { name: new RegExp(`^${copy.status.off}`) })
  );
  await waitFor(() =>
    expect(
      requestBody(fetchMock, "PATCH", "/api/admin/integrations/1")
    ).toEqual({ enabled: false })
  );
});

test("picking an install setting for an integration that is off saves it, then turns it on", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  const fetchMock = mockList({
    "/api/admin/integrations": [{ ...linear, enabled: false }, reports],
    "PUT /api/admin/integrations/1/installation-policy": {
      installation_policy: "REQUIRED",
    },
    "PATCH /api/admin/integrations/1": linear,
  });
  render(<IntegrationsPage />);
  const control = await screen.findByRole("button", {
    name: `Install setting of Linear: ${copy.status.off}`,
  });
  expect(control).toHaveTextContent(copy.status.off);
  await user.click(control);
  await user.click(
    screen.getByRole("option", {
      name: new RegExp(messages.skills.installationPolicy.REQUIRED.label),
    })
  );
  await waitFor(() =>
    expect(
      requestBody(fetchMock, "PATCH", "/api/admin/integrations/1")
    ).toEqual({ enabled: true })
  );
  const writes = fetchMock.mock.calls
    .filter(([, init]) => (init?.method ?? "GET") !== "GET")
    .map(([input, init]) => `${init?.method} ${String(input)}`);
  expect(writes).toEqual([
    "PUT /api/admin/integrations/1/installation-policy",
    "PATCH /api/admin/integrations/1",
  ]);
});

test("lists an integration that needs setup first", async () => {
  mockList();
  render(<IntegrationsPage />);
  const table = await screen.findByRole("table");
  const names = within(table)
    .getAllByRole("row")
    .slice(1)
    .map((row) => row.textContent ?? "");
  expect(names[0]).toContain("Reports API");
  expect(names[1]).toContain("Linear");
});

test("filters by kind and by search", async () => {
  const user = setupUser();
  mockList();
  render(<IntegrationsPage />);
  await screen.findByText("Linear");

  await user.click(screen.getByRole("button", { name: copy.filters.api }));
  expect(screen.queryByText("Linear")).not.toBeInTheDocument();
  expect(screen.getByText("Reports API")).toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: copy.filters.mcp }));
  expect(screen.getByText("Linear")).toBeInTheDocument();
  expect(screen.queryByText("Reports API")).not.toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "All" }));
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

test("the Add menu has MCP server and Custom API", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  mockList();
  render(<IntegrationsPage />);
  await screen.findByText("Linear");

  await user.click(screen.getByRole("button", { name: copy.add.label }));
  expect(
    (await screen.findAllByRole("menuitem")).map((item) => item.textContent)
  ).toEqual([copy.add.menu.mcpServer, copy.add.menu.customApi]);
});

test("an integration that needs setup keeps its install setting locked", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  mockFetch({
    "/api/admin/integrations": [{ ...reports, installation_policy: "DEFAULT" }],
  });
  render(<IntegrationsPage />);

  const select = await screen.findByRole("button", {
    name: `Install setting of Reports API: ${messages.skills.installationPolicy.DEFAULT.label}`,
  });
  expect(select).toHaveTextContent(
    messages.skills.installationPolicy.DEFAULT.label
  );
  await user.click(select);
  expect(
    screen.getByRole("option", {
      name: new RegExp(messages.skills.installationPolicy.REQUIRED.label),
    })
  ).toHaveAttribute("aria-disabled", "true");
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

  await user.click(
    await screen.findByRole("button", {
      name: `${copy.requested.title} (1)`,
    })
  );
  expect(screen.queryByText("Linear")).not.toBeInTheDocument();
  expect(screen.getByRole("searchbox", { name: copy.search })).toBeVisible();
  // The row opens the add form; its menu offers the same.
  const row = within(
    screen.getByRole("row", { name: "Add the airtable integration" })
  );
  expect(row.getByText("https://mcp.airtable.com/mcp")).toBeInTheDocument();
  expect(row.getByText("airtable-sync and 1 more")).toBeInTheDocument();
  expect(
    row.getByRole("button", { name: "More for airtable" })
  ).toBeInTheDocument();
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

test("each row has a menu with View details and Uninstall", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  mockList();
  render(<IntegrationsPage />);

  await user.click(
    await screen.findByRole("button", { name: "More actions for Linear" })
  );
  expect(
    (await screen.findAllByRole("menuitem")).map((item) => item.textContent)
  ).toEqual([
    messages.skills.adminTable.viewDetails,
    copy.detail.overview.delete.label,
  ]);
});

test("Select all and Uninstall removes every selected integration", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  const fetchMock = mockList({
    "DELETE /api/admin/integrations/1": null,
    "DELETE /api/admin/integrations/2": null,
  });
  render(<IntegrationsPage />);

  await screen.findByText("Linear");
  const moreActions = screen.getByRole("button", {
    name: messages.skills.bulk.moreActions,
  });
  expect(moreActions).toBeDisabled();

  await user.click(screen.getAllByRole("checkbox")[0]!);
  expect(screen.getByText("2 selected")).toBeInTheDocument();
  await uninstallSelected(user);

  await waitFor(() =>
    expect(
      fetchMock.mock.calls
        .filter(([, init]) => init?.method === "DELETE")
        .map(([input]) => String(input))
        .sort()
    ).toEqual(["/api/admin/integrations/1", "/api/admin/integrations/2"])
  );
});

test("says why an integration cannot be selected for Uninstall", async () => {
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

test("a server that an uninstalled integration served goes back to Requested", async () => {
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
  await uninstallSelected(user);

  expect(
    await screen.findByRole("button", {
      name: `${copy.requested.title} (1)`,
    })
  ).toBeVisible();
});

test("a search with no requested match keeps the Requested pill", async () => {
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

  // The pill stays, so the failure is not mistaken for no requests.
  await user.click(
    await screen.findByRole("button", { name: copy.requested.title })
  );
  expect(
    await screen.findByText(copy.requested.loadFailed)
  ).toBeInTheDocument();
});

test("a search clears the selection", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  mockList();
  render(<IntegrationsPage />);

  await screen.findByText("Linear");
  await user.click(screen.getAllByRole("checkbox")[0]!);
  expect(screen.getByText("2 selected")).toBeInTheDocument();
  await user.type(
    screen.getByRole("searchbox", { name: copy.search }),
    "Linear"
  );

  expect(screen.queryByText(/selected$/)).not.toBeInTheDocument();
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
    "/api/admin/integrations/presets": [],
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
  // The markdown source, since react-markdown is stubbed above.
  expect(
    screen.getByText(
      /\[Talk to sales\]\(https:\/\/www\.onyx\.app\/contact-sales\)/
    )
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
    (await screen.findAllByText(capsCopy.mcpServersTooltip))[0]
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
    await screen.findByText(capsCopy.mcpServersTooltip)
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

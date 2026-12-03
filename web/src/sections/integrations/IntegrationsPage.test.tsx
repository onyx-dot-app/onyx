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
  makeDetail,
  makeIntegration,
  mockFetch,
  requestBody,
} from "@tests/setup/integrationTestUtils";
import { makeAccess } from "@tests/setup/memberIntegrationTestUtils";

const copy = messages.admin.integrations;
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
  usePathname: () => "/admin/integrations",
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

// ── List ─────────────────────────────────────────────────────────────────────

test("shows each integration with its type, sign-in, install setting and status", async () => {
  mockList();
  render(<IntegrationsPage />);

  const table = await screen.findByRole("table");
  for (const column of Object.values(copy.columns))
    expect(within(table).getByText(column)).toBeInTheDocument();

  const linearRow = within(table).getByText("Linear").closest("tr");
  expect(linearRow).not.toBeNull();
  const row = within(linearRow as HTMLElement);
  expect(row.getByText(copy.shape.mcp_server)).toBeInTheDocument();
  expect(row.getByText("Each user (OAuth)")).toBeInTheDocument();
  expect(
    row.getByRole("combobox", { name: "Install setting of Linear" })
  ).toHaveValue(messages.skills.installationPolicy.AVAILABLE.label);
  expect(row.getByText(copy.status.ready)).toBeInTheDocument();

  const reportsRow = within(
    within(table).getByText("Reports API").closest("tr") as HTMLElement
  );
  expect(reportsRow.getByText(copy.shape.openapi)).toBeInTheDocument();
  expect(reportsRow.getByText("Organization API key")).toBeInTheDocument();
  expect(reportsRow.getByText("Weekly reports")).toBeInTheDocument();
  expect(
    reportsRow.queryByText("Owned by owner@example.com")
  ).not.toBeInTheDocument();
  expect(
    reportsRow.getByRole("combobox", {
      name: "Install setting of Reports API",
    })
  ).toHaveValue(messages.skills.installationPolicy.NOT_AVAILABLE.label);
  expect(reportsRow.getByText(copy.status.needsSetup)).toBeInTheDocument();
});

test("shows the owner when the integration has no description", async () => {
  mockFetch({
    "/api/admin/integrations": [{ ...reports, description: "" }],
  });
  render(<IntegrationsPage />);

  expect(
    await screen.findByText("Owned by owner@example.com")
  ).toBeInTheDocument();
});

test("on a phone the list shows only the name and the status", async () => {
  const width = window.innerWidth;
  window.innerWidth = 390;
  try {
    mockList();
    render(<IntegrationsPage />);

    const table = await screen.findByRole("table");
    await waitFor(() =>
      expect(
        within(table).queryByText(copy.columns.type)
      ).not.toBeInTheDocument()
    );
    expect(within(table).getByText(copy.columns.name)).toBeInTheDocument();
    expect(within(table).getByText(copy.columns.status)).toBeInTheDocument();
    expect(within(table).queryByText(copy.columns.signIn)).toBeNull();
    expect(within(table).queryByText(copy.columns.installation)).toBeNull();
    expect(
      screen.getByRole("button", { name: copy.filters.label })
    ).toBeInTheDocument();
  } finally {
    window.innerWidth = width;
  }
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
    await screen.findByRole("combobox", { name: "Install setting of Linear" })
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

test("a scoped manager sees the install setting and cannot change it", async () => {
  mockGlobalHolder = false;
  mockScopedManager = true;
  mockList();
  render(<IntegrationsPage />);
  expect(
    await screen.findByRole("combobox", { name: "Install setting of Linear" })
  ).toBeDisabled();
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

  await user.click(screen.getByRole("button", { name: copy.filters.label }));
  await user.click(screen.getByRole("option", { name: copy.filters.api }));
  expect(screen.queryByText("Linear")).not.toBeInTheDocument();
  expect(screen.getByText("Reports API")).toBeInTheDocument();

  await user.click(
    screen.getByRole("button", {
      name: `${copy.filters.label}: ${copy.filters.api}`,
    })
  );
  await user.click(screen.getByRole("option", { name: copy.filters.mcp }));
  expect(screen.getByText("Linear")).toBeInTheDocument();
  expect(screen.queryByText("Reports API")).not.toBeInTheDocument();

  await user.click(
    screen.getByRole("button", {
      name: `${copy.filters.label}: ${copy.filters.mcp}`,
    })
  );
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
  expect(
    screen.queryByRole("button", { name: copy.add.catalog.browse })
  ).not.toBeInTheDocument();
});

// ── Add ──────────────────────────────────────────────────────────────────────

test("the Add menu has MCP server, Custom API and the catalog", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  mockList();
  render(<IntegrationsPage />);
  await screen.findByText("Linear");

  await user.click(screen.getByRole("button", { name: copy.add.label }));
  expect(
    (await screen.findAllByRole("menuitem")).map((item) => item.textContent)
  ).toEqual([
    copy.add.menu.mcpServer,
    copy.add.menu.customApi,
    copy.add.menu.fromCatalog,
  ]);
});

test("From catalog in the Add menu opens the catalog", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  mockList({ "/api/admin/integrations/presets": [] });
  render(<IntegrationsPage />);
  await screen.findByText("Linear");

  await user.click(screen.getByRole("button", { name: copy.add.label }));
  await user.click(
    await screen.findByRole("menuitem", { name: copy.add.menu.fromCatalog })
  );
  expect(
    await screen.findByRole("dialog", {
      name: new RegExp(`^${copy.add.modal.catalog.title}`),
    })
  ).toBeInTheDocument();
});

test("the catalog section at the foot opens the catalog", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  mockList({ "/api/admin/integrations/presets": [] });
  render(<IntegrationsPage />);
  await screen.findByText("Linear");

  await user.click(
    screen.getByRole("button", { name: copy.add.catalog.browse })
  );
  expect(
    await screen.findByRole("dialog", {
      name: new RegExp(`^${copy.add.modal.catalog.title}`),
    })
  ).toBeInTheDocument();
  expect(
    await screen.findByRole("button", { name: "Sentry" })
  ).toBeInTheDocument();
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

test("at the MCP cap, the catalog's suggested MCP servers are disabled", async () => {
  mockAtMcpCap();
  render(<IntegrationsPage />);
  await screen.findByText("Reports API");

  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  await user.click(
    screen.getByRole("button", { name: copy.add.catalog.browse })
  );
  const dialog = await screen.findByRole("dialog", {
    name: new RegExp(`^${copy.add.modal.catalog.title}`),
  });
  expect(
    within(dialog).getByRole("button", { name: "Sentry" })
  ).toHaveAttribute("aria-disabled", "true");
});

test("at the MCP cap, a link that opens the MCP form shows the cap instead", async () => {
  mockAtMcpCap();
  render(<IntegrationsPage openAdd />);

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

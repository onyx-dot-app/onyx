import { render, screen, setupUser, within } from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";
import CustomizeIntegrationsPage from "@/sections/customize/CustomizeIntegrationsPage";
import messages from "@/i18n/messages/en.json";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => window.location.pathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
  useParams: () => ({}),
}));
let mockGlobalHolder = false;
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({
    isGlobalHolder: mockGlobalHolder,
    isScopedManager: false,
  }),
}));

const connected = { state: "connected", reason: null } as const;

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

const integrations = [
  makeMemberIntegration({
    id: 1,
    name: "Asana",
    status: connected,
    access: makeAccess({ state: "on" }),
  }),
  makeMemberIntegration({
    id: 2,
    name: "Box",
    status: connected,
    access: makeAccess({
      state: "turn_on",
      user_choice: null,
      user_enabled: false,
    }),
  }),
  makeMemberIntegration({ id: 3, name: "Canva" }),
  makeMemberIntegration({
    id: 4,
    name: "Drive",
    access: makeAccess({
      state: "no_access",
      user_enabled: false,
      shared_with_everyone: false,
    }),
  }),
];

beforeEach(() => {
  mockGlobalHolder = false;
  window.history.replaceState(null, "", "/app/customize/integrations");
});
afterEach(() => jest.restoreAllMocks());

function showInstalled() {
  window.history.replaceState(
    null,
    "",
    "/app/customize/integrations/installed"
  );
}

test("each installed card shows its kind", async () => {
  showInstalled();
  mockFetch({ "/api/integrations": integrations });
  render(<CustomizeIntegrationsPage />);

  expect(
    await screen.findByRole("button", { name: /^Installed \(\d+\)$/ })
  ).toBeVisible();
  const asana = await screen.findByRole("button", { name: "Open Asana" });
  expect(within(asana).getByText("MCP")).toBeVisible();
  // Every card here is installed, so the card does not say so.
  expect(
    within(asana).queryByText("Installed for you")
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Open Box" })
  ).not.toBeInTheDocument();
  expect(screen.queryByRole("switch")).not.toBeInTheDocument();
});

test("the page is the catalog, with no Installed pill", async () => {
  mockFetch({ "/api/integrations": integrations });
  const user = setupUser();
  render(<CustomizeIntegrationsPage />);

  for (const name of ["Box", "Canva"]) {
    const tile = await screen.findByRole("button", { name: `Open ${name}` });
    expect(within(tile).getByText("MCP")).toBeVisible();
    expect(
      within(tile).getByRole("button", { name: `Add ${name}` })
    ).toBeVisible();
  }
  expect(screen.queryByText("Asana")).not.toBeInTheDocument();
  expect(screen.queryByRole("tab")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: /More actions for/ })
  ).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "All" })).toBeVisible();
  expect(screen.getAllByText("Shared with you")).toHaveLength(2);

  expect(
    screen.queryByRole("button", { name: /^Installed \(/ })
  ).not.toBeInTheDocument();
});

test("+ on an integration that needs no sign-in installs it in one click", async () => {
  const fetchMock = mockFetch({
    "/api/integrations": integrations,
    "PUT /api/integrations/2/enabled": integrations[1],
  });
  render(<CustomizeIntegrationsPage />);

  await setupUser().click(
    await screen.findByRole("button", { name: "Add Box" })
  );

  expect(fetchMock).toHaveBeenCalledWith(
    "/api/integrations/2/enabled",
    expect.objectContaining({ method: "PUT" })
  );
  expect(window.location.pathname).toBe("/app/customize/integrations");
});

test("an integration the user cannot use is not shown", async () => {
  mockFetch({ "/api/integrations": integrations });
  render(<CustomizeIntegrationsPage />);
  await screen.findByRole("button", { name: "Open Box" });

  expect(screen.queryByText("Drive")).not.toBeInTheDocument();
});

test("a catalog that fails to load says so, not that nothing exists", async () => {
  mockGlobalHolder = true;
  mockFetch({
    "/api/integrations": integrations,
    "/api/admin/integrations": [],
    "/api/admin/integrations/presets": () => {
      throw new Error("boom");
    },
  });
  render(<CustomizeIntegrationsPage />);

  expect(
    await screen.findByText(messages.customize.integrations.loadFailed)
  ).toBeVisible();
});

test("a link to a preset that is already added says it is not available", async () => {
  mockGlobalHolder = true;
  window.history.replaceState(
    null,
    "",
    "/app/customize/integrations/new?preset=ZENDESK"
  );
  mockFetch({
    "/api/integrations": integrations,
    "/api/admin/integrations": [
      { id: 9, name: "Zendesk", preset_id: "ZENDESK" },
    ],
    "/api/admin/integrations/presets": [ZENDESK_PRESET],
  });
  render(<CustomizeIntegrationsPage />);

  expect(
    await screen.findByText(messages.customize.integrationPage.loadFailed)
  ).toBeVisible();
});

test("a manager sees the catalog and a link to the admin page", async () => {
  mockGlobalHolder = true;
  mockFetch({
    "/api/integrations": integrations,
    "/api/admin/integrations": [],
    "/api/admin/integrations/presets": [ZENDESK_PRESET],
  });
  render(<CustomizeIntegrationsPage />);

  expect(
    await screen.findAllByRole("button", { name: "Add Zendesk" })
  ).toHaveLength(2);
  expect(
    screen.queryByRole("button", { name: "Add Sentry" })
  ).not.toBeInTheDocument();
  expect(
    screen.getByRole("link", {
      name: "Manage integrations for your organization",
    })
  ).toHaveAttribute("href", "/admin/integrations");
});

test("a member without manage:actions sees no catalog", async () => {
  mockFetch({ "/api/integrations": integrations });
  render(<CustomizeIntegrationsPage />);
  await screen.findByRole("button", { name: "Open Box" });

  expect(
    screen.queryByRole("button", { name: "Add Zendesk" })
  ).not.toBeInTheDocument();
});

test("Required integrations come first", async () => {
  showInstalled();
  mockFetch({
    "/api/integrations": [
      ...integrations,
      makeMemberIntegration({
        id: 5,
        name: "Zendesk",
        status: connected,
        access: makeAccess({ state: "on", installation_policy: "REQUIRED" }),
      }),
    ],
  });
  render(<CustomizeIntegrationsPage />);
  await screen.findByText("Zendesk");

  const order = screen
    .getAllByRole("button", { name: /^Open / })
    .map((row) => row.getAttribute("aria-label"));
  expect(order).toEqual(["Open Zendesk", "Open Asana"]);
});

test("an integration waiting for an admin's setup is not shown", async () => {
  mockFetch({
    "/api/integrations": [
      ...integrations,
      makeMemberIntegration({
        id: 6,
        name: "Vault Mirror",
        auth_mode: "shared",
        auth_method: "api_key",
        status: { state: "not_set_up", reason: null },
        access: makeAccess({ state: "turn_on", user_enabled: false }),
      }),
    ],
  });
  render(<CustomizeIntegrationsPage />);
  await screen.findByRole("button", { name: "Open Box" });

  expect(screen.queryByText("Vault Mirror")).not.toBeInTheDocument();
});

test("a search with no match says so and can be cleared", async () => {
  mockFetch({ "/api/integrations": integrations });
  const user = setupUser();
  render(<CustomizeIntegrationsPage />);
  await screen.findByRole("button", { name: "Open Box" });

  await user.type(screen.getByRole("searchbox"), "zzzz");
  expect(screen.getByText("No matching integrations")).toBeVisible();

  await user.click(
    screen.getByRole("button", { name: "Show all integrations" })
  );
  expect(screen.getByRole("button", { name: "Open Box" })).toBeVisible();
});

test("a source with more than its preview shows View all, which opens the rest", async () => {
  const shared = Array.from({ length: 12 }, (_, i) =>
    makeMemberIntegration({
      id: 100 + i,
      name: `Shared ${String(i + 1).padStart(2, "0")}`,
      status: connected,
      access: makeAccess({
        state: "turn_on",
        user_choice: null,
        user_enabled: false,
      }),
    })
  );
  mockFetch({ "/api/integrations": shared });
  const user = setupUser();
  render(<CustomizeIntegrationsPage />);

  const section = await screen.findByRole("region", {
    name: "Shared with you",
  });
  expect(
    within(section).getAllByRole("button", { name: /^Open Shared/ })
  ).toHaveLength(9);

  await user.click(
    within(section).getByRole("button", { name: "View all (12)" })
  );

  expect(
    await screen.findAllByRole("button", { name: /^Open Shared/ })
  ).toHaveLength(12);
  expect(
    screen.queryByRole("button", { name: /^View all/ })
  ).not.toBeInTheDocument();
});

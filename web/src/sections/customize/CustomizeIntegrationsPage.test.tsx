import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";
import CustomizeIntegrationsPage from "@/sections/customize/CustomizeIntegrationsPage";
import messages from "@/i18n/messages/en.json";

const catalogCopy = messages.customize.catalog;
const sections = catalogCopy.sections;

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
let mockAdmin = false;
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ isAdmin: mockAdmin }),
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
      user_choice: null,
      shared_with_everyone: false,
    }),
  }),
];

/** A catalog card, found by its name. */
function findCard(name: string): Promise<HTMLElement> {
  return screen.findByLabelText(name, { selector: ".opal-select-card" });
}

beforeEach(() => {
  mockGlobalHolder = false;
  mockAdmin = false;
  window.history.replaceState(null, "", "/app/customize/integrations");
});
afterEach(() => jest.restoreAllMocks());

test("the user's own integration is Created by you; any other is From your organization", async () => {
  mockGlobalHolder = true;
  mockFetch({
    "/api/integrations": [
      ...integrations,
      makeMemberIntegration({
        id: 7,
        name: "My Server",
        status: connected,
        access: makeAccess({ state: "on", is_owner: true }),
      }),
      makeMemberIntegration({
        id: 8,
        name: "Shared Server",
        status: connected,
        access: makeAccess({ state: "on", shared_with_everyone: false }),
      }),
    ],
    "/api/admin/integrations": [],
    "/api/admin/integrations/presets": [],
  });
  render(<CustomizeIntegrationsPage />);

  const organization = await screen.findByRole("region", {
    name: sections.organization,
  });
  for (const name of ["Asana", "Box", "Shared Server"])
    expect(within(organization).getByText(name)).toBeInTheDocument();
  expect(screen.queryByText("My Server")).not.toBeInTheDocument();
  await setupUser().click(
    screen.getByRole("tab", { name: catalogCopy.filters.mine })
  );
  expect(`${window.location.pathname}${window.location.search}`).toBe(
    "/app/customize/integrations?filter=mine"
  );
});

test("an installed card has Uninstall in its menu, and a Required one shows a badge", async () => {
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
  const user = setupUser();

  const zendesk = await findCard("Zendesk");
  expect(within(zendesk).getByText(catalogCopy.state.required)).toBeVisible();
  await user.click(
    screen.getByRole("button", {
      name: catalogCopy.state.menuLabel.replace("{name}", "Asana"),
    })
  );
  expect(
    await screen.findByRole("menuitem", { name: catalogCopy.state.uninstall })
  ).toBeVisible();
});

test("a Required card that needs the user's sign-in shows the badge, then Sign in", async () => {
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({
        id: 5,
        name: "Zendesk",
        status: { state: "not_connected", reason: null },
        access: makeAccess({
          state: "sign_in",
          installation_policy: "REQUIRED",
        }),
      }),
    ],
  });
  render(<CustomizeIntegrationsPage />);

  const zendesk = await findCard("Zendesk");
  const badge = within(zendesk).getByText(catalogCopy.state.required);
  const signIn = within(zendesk).getByRole("button", {
    name: "Sign in to Zendesk",
  });
  expect(
    badge.compareDocumentPosition(signIn) & Node.DOCUMENT_POSITION_FOLLOWING
  ).toBeTruthy();
  expect(
    within(zendesk).queryByRole("button", { name: "Install Zendesk" })
  ).not.toBeInTheDocument();
});

test("an integration waiting for setup shows Needs setup to a manager and is hidden from a member", async () => {
  const waiting = makeMemberIntegration({
    id: 6,
    name: "Vault Mirror",
    auth_mode: "shared",
    auth_method: "api_key",
    status: { state: "not_set_up", reason: "Add the organization key." },
    access: makeAccess({
      state: "turn_on",
      user_enabled: false,
      can_manage: true,
    }),
  });
  mockFetch({ "/api/integrations": [...integrations, waiting] });
  const { unmount } = render(<CustomizeIntegrationsPage />);

  const card = await findCard("Vault Mirror");
  expect(within(card).getByText(catalogCopy.state.needsSetup)).toBeVisible();
  expect(within(card).getByText("Add the organization key.")).toBeVisible();
  unmount();

  mockFetch({
    "/api/integrations": [
      ...integrations,
      {
        ...waiting,
        access: makeAccess({
          state: "turn_on",
          can_manage: false,
          user_choice: null,
        }),
      },
    ],
  });
  render(<CustomizeIntegrationsPage />);
  await findCard("Box");
  expect(screen.queryByText("Vault Mirror")).not.toBeInTheDocument();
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
        access: makeAccess({ state: "on" }),
      }),
      makeMemberIntegration({
        id: 8,
        name: "Docs Server",
        description: null,
        server_url: "https://mcp.example.com/mcp",
        status: connected,
        access: makeAccess({ state: "on" }),
      }),
    ],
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

test("a search matches the description that each card shows", async () => {
  mockGlobalHolder = true;
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({
        id: 7,
        name: "Team Linear",
        description: null,
        preset_id: "LINEAR",
        status: connected,
        access: makeAccess({ state: "on" }),
      }),
      makeMemberIntegration({
        id: 8,
        name: "Docs Server",
        description: null,
        server_url: "https://mcp.example.com/mcp",
        status: connected,
        access: makeAccess({ state: "on" }),
      }),
    ],
    "/api/admin/integrations": [],
    "/api/admin/integrations/presets": [ZENDESK_PRESET],
  });
  const user = setupUser();
  render(<CustomizeIntegrationsPage />);
  await findCard("Docs Server");
  const search = screen.getByRole("searchbox");

  await user.type(search, "mcp.example.com");
  expect(await findCard("Docs Server")).toBeVisible();
  expect(screen.queryByRole("link", { name: "Team Linear" })).toBeNull();

  for (const [description, name] of [
    [messages.customize.integrations.presetDescriptions.LINEAR, "Team Linear"],
    [messages.customize.integrations.presetDescriptions.ZENDESK, "Zendesk"],
  ] as const) {
    await user.clear(search);
    await user.type(search, description);
    expect(await findCard(name)).toBeVisible();
  }
});

test("a ready-made app to set up shows the app's description", async () => {
  mockGlobalHolder = true;
  mockFetch({
    "/api/integrations": integrations,
    "/api/admin/integrations": [],
    "/api/admin/integrations/presets": [ZENDESK_PRESET],
  });
  render(<CustomizeIntegrationsPage />);

  const card = await findCard("Zendesk");
  expect(
    within(card).getByText(
      messages.customize.integrations.presetDescriptions.ZENDESK
    )
  ).toBeVisible();
});

test("+ on an integration that needs no sign-in installs it in one click", async () => {
  const fetchMock = mockFetch({
    "/api/integrations": integrations,
    "PUT /api/integrations/2/enabled": integrations[1],
  });
  render(<CustomizeIntegrationsPage />);

  await setupUser().click(
    await screen.findByRole("button", { name: "Install Box" })
  );

  expect(fetchMock).toHaveBeenCalledWith(
    "/api/integrations/2/enabled",
    expect.objectContaining({ method: "PUT" })
  );
  expect(window.location.pathname).toBe("/app/customize/integrations");
});

test("a sign-in from the catalog returns to the catalog's filter and search", async () => {
  window.history.replaceState(
    null,
    "",
    "/app/customize/integrations?filter=mine&q=notion&utm_source=docs"
  );
  jest.spyOn(window, "open").mockReturnValue({
    closed: false,
    close: jest.fn(),
    location: { href: "" },
  } as never);
  const notion = makeMemberIntegration({
    id: 9,
    name: "Notion",
    access: makeAccess({
      state: "turn_on",
      is_owner: true,
      user_choice: null,
      user_enabled: false,
    }),
  });
  const fetchMock = mockFetch({
    "/api/integrations": [notion],
    "PUT /api/integrations/9/enabled": notion,
    "POST /api/integrations/9/oauth/start": {
      authorization_url: "https://auth.example.com",
    },
  });
  render(<CustomizeIntegrationsPage />);

  await setupUser().click(
    await screen.findByRole("button", { name: "Install Notion" })
  );

  await waitFor(() =>
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/integrations/9/oauth/start",
      expect.objectContaining({ method: "POST" })
    )
  );
  const start = fetchMock.mock.calls.find(
    ([url]) => url === "/api/integrations/9/oauth/start"
  );
  expect(JSON.parse(String(start?.[1]?.body))).toMatchObject({
    return_path:
      "/app/customize/integrations?filter=mine&q=notion&utm_source=docs",
  });
});

test("an integration the user cannot use is not shown", async () => {
  mockFetch({ "/api/integrations": integrations });
  render(<CustomizeIntegrationsPage />);
  await findCard("Box");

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

test("an admin sees the apps to set up and a link to the admin page", async () => {
  mockGlobalHolder = true;
  mockAdmin = true;
  mockFetch({
    "/api/integrations": integrations,
    "/api/admin/integrations": [],
    "/api/admin/integrations/presets": [ZENDESK_PRESET],
  });
  render(<CustomizeIntegrationsPage />);

  // Apps that nobody added yet are From Onyx, with Set up.
  const builtins = await screen.findByRole("region", {
    name: sections.builtin,
  });
  expect(
    within(builtins).getByRole("button", { name: "Add Zendesk" })
  ).toBeVisible();
  expect(
    screen.getByRole("link", {
      name: messages.customize.integrations.adminSettings,
    })
  ).toHaveAttribute("href", "/admin/integrations");
});

test("a scoped manager who is no admin gets no link to the admin page", async () => {
  mockGlobalHolder = true;
  mockFetch({
    "/api/integrations": integrations,
    "/api/admin/integrations": [],
    "/api/admin/integrations/presets": [ZENDESK_PRESET],
  });
  render(<CustomizeIntegrationsPage />);

  await screen.findByRole("region", { name: sections.builtin });
  expect(
    screen.queryByRole("link", {
      name: messages.customize.integrations.adminSettings,
    })
  ).not.toBeInTheDocument();
});

test("a member without manage:actions sees no apps to set up", async () => {
  mockFetch({ "/api/integrations": integrations });
  render(<CustomizeIntegrationsPage />);
  await findCard("Box");

  expect(
    screen.queryByRole("button", { name: "Add Zendesk" })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("region", { name: sections.builtin })
  ).not.toBeInTheDocument();
});

test("a search with no match says so and can be cleared", async () => {
  mockFetch({ "/api/integrations": integrations });
  const user = setupUser();
  render(<CustomizeIntegrationsPage />);
  await findCard("Box");

  await user.type(screen.getByRole("searchbox"), "zzzz");
  expect(screen.getByText("No matching integrations")).toBeVisible();

  await user.click(screen.getByRole("button", { name: "Clear search" }));
  expect(await findCard("Box")).toBeVisible();
});

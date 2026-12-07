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
    await screen.findByRole("link", { name: /^Installed \(\d+\)$/ })
  ).toBeVisible();
  const asana = await screen.findByRole("button", { name: "Open Asana" });
  expect(within(asana).getByText("MCP")).toBeVisible();
  // Every card here is installed, so the card does not say so.
  expect(
    within(asana).queryByText("Installed for you")
  ).not.toBeInTheDocument();
  // Integrations that are not installed are in the catalog, not here.
  expect(
    screen.queryByRole("button", { name: "Open Box" })
  ).not.toBeInTheDocument();
  expect(screen.queryByRole("switch")).not.toBeInTheDocument();
});

test("the installed view keeps every App under one kind", async () => {
  showInstalled();
  const installed = { status: connected, access: makeAccess({ state: "on" }) };
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({
        ...installed,
        id: 1,
        name: "GitHub",
        kind: "api",
        shape: "preset",
      }),
      makeMemberIntegration({
        ...installed,
        id: 2,
        name: "Internal API",
        kind: "api",
        shape: "custom",
      }),
    ],
  });
  render(<CustomizeIntegrationsPage />);

  await screen.findByRole("button", { name: "Open GitHub" });
  const kinds = screen.getAllByRole("region");
  expect(kinds.map((region) => region.ariaLabel)).toEqual(["App"]);
  expect(within(kinds[0]!).getByText("Internal API")).toBeInTheDocument();
});

test("the page is the catalog, and its Installed pill opens the installed view", async () => {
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
  // All, then the one source as a pill and as the section heading.
  expect(screen.getByRole("button", { name: "All" })).toBeVisible();
  expect(screen.getAllByText("From your organization")).toHaveLength(2);

  const installedPill = screen.getByRole("link", { name: "Installed (1)" });
  expect(installedPill).toHaveAttribute(
    "href",
    "/app/customize/integrations/installed"
  );
  await user.click(installedPill);
  expect(window.location.pathname).toBe(
    "/app/customize/integrations/installed"
  );
});

test("with nothing installed, the catalog has no Installed pill", async () => {
  mockFetch({
    "/api/integrations": integrations.filter(
      (item) => item.access.state !== "on"
    ),
  });
  render(<CustomizeIntegrationsPage />);

  await screen.findByRole("button", { name: "Open Box" });
  expect(
    screen.queryByRole("link", { name: /^Installed \(/ })
  ).not.toBeInTheDocument();
});

test("under All, a source of more than nine shows eight cards and View more", async () => {
  const organization = messages.customize.catalog.groups.organization;
  const many = (count: number) =>
    Array.from({ length: count }, (_, index) =>
      makeMemberIntegration({ id: index + 1, name: `Tool ${index + 1}` })
    );
  mockFetch({ "/api/integrations": many(10) });
  const user = setupUser();
  const { rerender, unmount } = render(<CustomizeIntegrationsPage />);

  const section = await screen.findByRole("region", { name: organization });
  expect(
    within(section).getAllByRole("button", { name: /^Open Tool / })
  ).toHaveLength(8);
  await user.click(
    within(section).getByRole("button", { name: `View more: ${organization}` })
  );
  // The source opens in the URL with all of its cards, and its pill takes
  // the focus from the View more card, which goes away.
  expect(window.location.search).toBe("?source=organization");
  rerender(<CustomizeIntegrationsPage />);
  expect(screen.getAllByRole("button", { name: /^Open Tool / })).toHaveLength(
    10
  );
  expect(
    screen.queryByRole("button", { name: /^View more/ })
  ).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: organization })).toHaveFocus();
  unmount();

  // Nine fit in full.
  window.history.replaceState(null, "", "/app/customize/integrations");
  mockFetch({ "/api/integrations": many(9) });
  render(<CustomizeIntegrationsPage />);
  expect(
    within(
      await screen.findByRole("region", { name: organization })
    ).getAllByRole("button", { name: /^Open Tool / })
  ).toHaveLength(9);
  expect(
    screen.queryByRole("button", { name: /^View more/ })
  ).not.toBeInTheDocument();
});

test("the open source is still open after a visit to one of its items", async () => {
  const user = setupUser();
  mockFetch({ "/api/integrations": integrations });
  window.history.replaceState(
    null,
    "",
    "/app/customize/integrations?source=organization"
  );
  const { unmount } = render(<CustomizeIntegrationsPage />);

  const box = await screen.findByRole("button", { name: "Open Box" });
  // Only the open source shows, with no title link to open it.
  expect(
    screen.getByRole("button", { name: "From your organization" })
  ).toHaveAttribute("data-interactive-state", "selected");
  expect(screen.queryByRole("region")).not.toBeInTheDocument();
  await user.click(box);
  expect(window.location.pathname).toBe("/app/customize/integrations/2");
  unmount();

  // Back to the catalog: the item page left the source in the history entry.
  window.history.back();
  await new Promise((resolve) =>
    window.addEventListener("popstate", resolve, { once: true })
  );
  render(<CustomizeIntegrationsPage />);
  await screen.findByRole("button", { name: "Open Box" });
  expect(
    screen.getByRole("button", { name: "From your organization" })
  ).toHaveAttribute("data-interactive-state", "selected");
});

test("with every integration installed, the catalog says so", async () => {
  mockFetch({
    "/api/integrations": integrations.filter(
      (item) => item.access.state === "on"
    ),
  });
  render(<CustomizeIntegrationsPage />);

  expect(
    await screen.findByText(messages.customize.integrations.available.none)
  ).toBeVisible();
  expect(
    screen.queryByText(messages.customize.integrations.empty.title)
  ).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Installed (1)" })).toBeVisible();
});

test("the catalog groups organization-wide, shared and own integrations", async () => {
  const available = {
    state: "turn_on",
    user_choice: null,
    user_enabled: false,
  } as const;
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({
        id: 1,
        name: "Box",
        status: connected,
        access: makeAccess({ ...available, shared_with_everyone: false }),
      }),
      makeMemberIntegration({
        id: 2,
        name: "Canva",
        status: connected,
        access: makeAccess({ ...available, shared_with_everyone: true }),
      }),
      makeMemberIntegration({
        id: 3,
        name: "Drive",
        status: connected,
        access: makeAccess({
          ...available,
          shared_with_everyone: true,
          is_owner: true,
          // The server hides the owner of an organization-wide integration.
          owner_email: null,
        }),
      }),
    ],
  });
  render(<CustomizeIntegrationsPage />);

  await screen.findByRole("button", { name: "Open Box" });
  const sources = screen.getAllByRole("region");
  expect(sources.map((region) => region.ariaLabel)).toEqual([
    "From your organization",
    "Shared with you",
    "Created by you",
  ]);
  expect(within(sources[0]!).getByText("Canva")).toBeInTheDocument();
  expect(within(sources[1]!).getByText("Box")).toBeInTheDocument();
  // The user's own integration stays theirs when shared with everyone.
  expect(within(sources[2]!).getByText("Drive")).toBeInTheDocument();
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

  // The tile and its + button both add the preset.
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

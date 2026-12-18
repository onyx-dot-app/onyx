import { PointerEventsCheckLevel } from "@testing-library/user-event";
import {
  cleanup,
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { mockFetch, requestBody } from "@tests/setup/integrationTestUtils";
import CustomizePluginsPage from "@/sections/customize/CustomizePluginsPage";
import {
  ORGANIZATION_LIBRARY,
  builtinFixture,
  customFixture,
  githubMarketplace,
  userUploads,
} from "@/lib/skills/__fixtures__/picker";
import messages from "@/i18n/messages/en.json";
import type { PluginUnusedPart } from "@/lib/plugins/types";
import type { CustomSkill } from "@/lib/skills/types";
import {
  MARKETPLACE_ID,
  detailFixture,
  summaryFixture,
} from "@/sections/marketplaces/__fixtures__/marketplace";

const catalogCopy = messages.customize.catalog;
const placementCopy = catalogCopy.placement;

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => window.location.pathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
  useParams: () => mockParams,
}));
let mockParams: { pluginId?: string } = {};
jest.mock("@/sections/plugins/MemberPluginDetailPage", () => ({
  __esModule: true,
  default: ({ pluginId }: { pluginId: string }) => (
    <p>Plugin page {pluginId}</p>
  ),
}));
// An organization-wide manager and admin, unless a test makes the user a
// member. A member may hold only the permission to create plugins.
let mockManager = true;
let mockCreator = false;
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: (permission: string) => ({
    isGlobalHolder:
      mockManager ||
      (mockCreator &&
        permission ===
          jest.requireActual("@/lib/types").Permission.CREATE_PLUGINS),
    isScopedManager: false,
  }),
}));
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({
    user: { id: "user-me", email: "me@example.com" },
    isAdmin: mockManager,
    adminCapabilities: mockManager ? ["admin"] : [],
  }),
}));

afterEach(() => {
  mockManager = true;
  mockCreator = false;
  mockParams = {};
});

function plugin(id: string, name: string, over: Partial<CustomSkill> = {}) {
  return customFixture({
    id,
    name,
    kind: "plugin",
    owner: { id: "user-me", email: "me@example.com" },
    ...over,
  });
}

test("the catalog leaves out the private plugins of other members", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  mockFetch({
    "/api/plugins": {
      builtins: [],
      customs: [
        plugin("mine", "my-kit"),
        plugin("theirs", "their-kit", {
          owner: { id: "other", email: "other@example.com" },
          member_visible: false,
        }),
      ],
    },
  });
  render(<CustomizePluginsPage />);

  expect(await screen.findByText("my-kit")).toBeInTheDocument();
  expect(screen.queryByText("their-kit")).not.toBeInTheDocument();
});

test("a plugin that is only a root SKILL.md is left out", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  mockFetch({
    "/api/plugins": {
      builtins: [],
      customs: [
        plugin("kit", "my-kit"),
        plugin("lone", "lone-skill", { kind: "skill" }),
      ],
    },
  });
  render(<CustomizePluginsPage />);

  expect(await screen.findByText("my-kit")).toBeInTheDocument();
  expect(screen.queryByText("lone-skill")).not.toBeInTheDocument();
});

test("a plugin card with a part that does not run in Onyx says Partly supported", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  const unusedParts: PluginUnusedPart[] = ["agents"];
  mockFetch({
    "/api/plugins": {
      builtins: [],
      customs: [
        plugin("partly", "partly-kit", {
          enabled: false,
          plugin: {
            manifest: {
              name: "partly-kit",
              version: null,
              description: null,
              author: null,
              homepage: null,
              repository: null,
              license: null,
              keywords: [],
              unused_parts: unusedParts,
            },
            skills: [],
            needs: [],
            hooks: [],
          },
        }),
        plugin("full", "full-kit", { enabled: false }),
      ],
    },
  });
  render(<CustomizePluginsPage />);

  const partly = (await screen.findByRole("link", { name: "partly-kit" }))
    .parentElement!;
  expect(
    within(partly).getByText(messages.customize.skills.partlySupported)
  ).toBeVisible();
  const full = screen.getByRole("link", { name: "full-kit" }).parentElement!;
  expect(
    within(full).queryByText(messages.customize.skills.partlySupported)
  ).not.toBeInTheDocument();
});

test("the Partly supported tag says on hover what Onyx does not run and that the skills work", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  const hook = (supported: boolean) => ({
    event: "PreToolUse",
    matcher: null,
    type: "command",
    command: "./check.sh",
    arguments: null,
    timeout_seconds: null,
    block_on_failure: false,
    unsupported_reason: supported ? null : "Not supported",
    supported,
  });
  mockFetch({
    "/api/plugins": {
      builtins: [],
      customs: [
        plugin("partly", "partly-kit", {
          enabled: false,
          plugin: {
            manifest: {
              name: "partly-kit",
              version: null,
              description: null,
              author: null,
              homepage: null,
              repository: null,
              license: null,
              keywords: [],
              unused_parts: ["commands"],
            },
            skills: [],
            needs: [],
            hooks: [hook(false), hook(false), hook(true)],
          },
        }),
      ],
    },
  });
  render(<CustomizePluginsPage />);

  const tag = (
    await screen.findByText(messages.customize.skills.partlySupported)
  ).closest(".opal-tag")!;
  await setupUser().hover(tag);
  expect(await screen.findByRole("tooltip")).toHaveTextContent(
    "Not used in Onyx: Commands and Hooks Onyx skips (2). Its skills work."
  );
});

test("a plugin card opens the plugin's page", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  mockFetch({
    "/api/plugins": {
      builtins: [],
      customs: [plugin("kit", "my-kit", { enabled: false })],
    },
  });
  render(<CustomizePluginsPage />);

  await setupUser().click(await screen.findByText("my-kit"));

  expect(window.location.pathname).toBe("/app/customize/plugins/kit");
});

test("a plugin URL whose id is not a UUID opens the plugin page, which says it is not available", async () => {
  mockParams = { pluginId: "nope" };
  window.history.replaceState(null, "", "/app/customize/plugins/nope");
  mockFetch({ "/api/plugins": { builtins: [], customs: [] } });
  render(<CustomizePluginsPage />);

  expect(await screen.findByText("Plugin page nope")).toBeInTheDocument();
});

test("a plugin whose version has errors shows to an editor with Has errors and no Install", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  mockFetch({
    "/api/plugins": {
      builtins: [],
      customs: [
        plugin("broken", "broken-kit", {
          owner: { id: "other", email: "other@example.com" },
          user_permission: "EDITOR",
          enabled: false,
          can_toggle: false,
          is_valid: false,
        }),
      ],
    },
  });
  render(<CustomizePluginsPage />);

  expect(await screen.findByText("broken-kit")).toBeVisible();
  expect(
    screen.getByText(
      `${placementCopy.source.sharedBy.replace("{name}", "other@example.com")} · ${messages.customize.detail.status.invalid}`
    )
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Enable broken-kit" })
  ).not.toBeInTheDocument();
});

test("with no plugins and no marketplaces, one empty state offers upload and add marketplace", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  mockFetch({
    "/api/plugins": { builtins: [], customs: [] },
    "/api/marketplaces": { marketplaces: [] },
  });
  render(<CustomizePluginsPage />);

  expect(
    await screen.findByRole("button", { name: "Upload plugin" })
  ).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Add marketplace" })
  ).toBeInTheDocument();
  expect(screen.getAllByText("No plugins yet")).toHaveLength(1);
  expect(
    screen.queryByRole("table", { name: "Marketplaces" })
  ).not.toBeInTheDocument();
  // Only the admin panel has marketplaces that no one adds.
  expect(
    screen.queryByRole("button", { name: "Manage marketplaces" })
  ).not.toBeInTheDocument();
  expect(document.getElementById("marketplaces")).toBeNull();
});

test("with no plugins, a marketplace in its first sync shows in the table as Syncing", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins?marketplaces=");
  mockFetch({
    "/api/plugins": { builtins: [], customs: [] },
    "/api/marketplaces": {
      marketplaces: [
        summaryFixture({
          syncing: true,
          plugin_count: 0,
          last_synced_at: null,
          last_synced_revision: null,
        }),
      ],
    },
  });
  render(<CustomizePluginsPage />);

  const table = await screen.findByRole("table", { name: "Marketplaces" });
  expect(within(table).getByText("Syncing")).toBeInTheDocument();
});

test("the empty state offers add marketplace only once the marketplaces load", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  mockFetch({
    "/api/plugins": { builtins: [], customs: [] },
    "/api/marketplaces": () => new Promise<never>(() => undefined),
  });
  render(<CustomizePluginsPage />);

  expect(
    await screen.findByRole("button", { name: "Upload plugin" })
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Add marketplace" })
  ).not.toBeInTheDocument();
});

test("Manage marketplaces in the Add menu opens the marketplaces page under Plugins", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  mockFetch({
    "/api/plugins": { builtins: [], customs: [] },
    "/api/marketplaces": {
      marketplaces: [summaryFixture({ scope: "company" })],
    },
  });
  render(<CustomizePluginsPage />);

  expect(
    screen.queryByRole("table", { name: "Marketplaces" })
  ).not.toBeInTheDocument();
  const user = setupUser();
  await user.click(await screen.findByRole("button", { name: "Add" }));
  await user.click(
    await screen.findByRole("menuitem", { name: /Manage marketplaces/ })
  );
  expect(window.location.search).toBe("?marketplaces=");
  // The title row reads Plugins › Marketplaces.
  const title = await screen.findByLabelText("admin-page-title");
  expect(within(title).getByRole("link", { name: "Plugins" })).toHaveAttribute(
    "href",
    "/app/customize/plugins"
  );
  const table = await screen.findByRole("table", { name: "Marketplaces" });
  expect(within(table).getAllByText("acme/plugins").length).toBeGreaterThan(0);
  expect(within(table).getAllByRole("row")).toHaveLength(2);
  expect(
    within(table).queryByText("Organization library")
  ).not.toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Add marketplace" }));
  expect(window.location.search).toBe("?marketplaces=new");
  expect(
    await screen.findByRole("textbox", { name: "Repository" })
  ).toBeInTheDocument();
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  // The add page reads Plugins › Marketplaces › Add Marketplace.
  const addTitle = screen.getByLabelText("admin-page-title");
  expect(
    within(addTitle)
      .getAllByRole("link")
      .map((link) => [link.textContent, link.getAttribute("href")])
  ).toEqual([
    ["Plugins", "/app/customize/plugins"],
    ["Marketplaces", "/app/customize/plugins?marketplaces="],
  ]);
});

test("the Add menu has Upload plugin, then a divider, Add marketplace and Manage marketplaces", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  mockFetch({
    "/api/plugins": { builtins: [], customs: [] },
    "/api/marketplaces": {
      marketplaces: [summaryFixture({ scope: "company" })],
    },
  });
  render(<CustomizePluginsPage />);

  const user = setupUser();
  await user.click(await screen.findByRole("button", { name: "Add" }));
  const menu = await screen.findByRole("menu");
  expect(
    within(menu)
      .getAllByRole("menuitem")
      .map((item) => item.textContent)
  ).toEqual(["Upload plugin", "Add marketplace", "Manage marketplaces"]);
  // One divider, between the upload and the marketplaces.
  const dividers = menu.querySelectorAll(".opal-divider");
  expect(dividers).toHaveLength(1);
  expect(
    dividers[0]!.compareDocumentPosition(
      within(menu).getByRole("menuitem", { name: /Add marketplace/ })
    ) & Node.DOCUMENT_POSITION_FOLLOWING
  ).toBeTruthy();
  // The marketplaces have no button of their own in the header.
  expect(
    screen.queryByRole("button", { name: /marketplaces/i })
  ).not.toBeInTheDocument();
  await user.click(
    within(menu).getByRole("menuitem", { name: /Add marketplace/ })
  );
  expect(window.location.search).toBe("?marketplaces=new");
  expect(
    await screen.findByRole("textbox", { name: "Repository" })
  ).toBeInTheDocument();
});

test("a member who cannot add plugins views the marketplaces from the header", async () => {
  mockManager = false;
  window.history.replaceState(null, "", "/app/customize/plugins");
  mockFetch({
    "/api/plugins": { builtins: [], customs: [plugin("kit", "my-kit")] },
    "/api/marketplaces": {
      marketplaces: [summaryFixture({ scope: "company", can_manage: false })],
    },
  });
  render(<CustomizePluginsPage />);

  await screen.findByText("my-kit");
  expect(screen.queryByRole("button", { name: "Add" })).not.toBeInTheDocument();
  await setupUser().click(
    await screen.findByRole("button", {
      name: messages.customize.plugins.viewMarketplaces,
    })
  );
  expect(window.location.search).toBe("?marketplaces=");
});

test("a marketplace opens on its own page under Plugins › Marketplaces", async () => {
  window.history.replaceState(
    null,
    "",
    `/app/customize/plugins?marketplaces=${MARKETPLACE_ID}`
  );
  mockFetch({
    "/api/plugins": { builtins: [], customs: [] },
    "/api/marketplaces": { marketplaces: [summaryFixture()] },
    [`/api/marketplaces/${MARKETPLACE_ID}`]: detailFixture(),
  });
  render(<CustomizePluginsPage />);

  expect(
    await screen.findByRole("heading", {
      level: 1,
      name: new RegExp(`^${detailFixture().name}`),
    })
  ).toBeInTheDocument();
  const title = screen.getByLabelText("admin-page-title");
  expect(within(title).getByRole("link", { name: "Plugins" })).toHaveAttribute(
    "href",
    "/app/customize/plugins"
  );
  const marketplaces = within(title).getByRole("link", {
    name: "Marketplaces",
  });
  expect(marketplaces).toHaveAttribute(
    "href",
    "/app/customize/plugins?marketplaces="
  );
  await setupUser().click(marketplaces);
  expect(window.location.search).toBe("?marketplaces=");
});

test("a marketplace page has no empty menu for an owner who cannot add plugins", async () => {
  mockManager = false;
  window.history.replaceState(
    null,
    "",
    `/app/customize/plugins?marketplaces=${MARKETPLACE_ID}`
  );
  mockFetch({
    "/api/plugins": { builtins: [], customs: [] },
    "/api/marketplaces": { marketplaces: [summaryFixture()] },
    [`/api/marketplaces/${MARKETPLACE_ID}`]: detailFixture(),
  });
  render(<CustomizePluginsPage />);

  // Sync now and Replace login need the permission. Delete does not.
  expect(
    await screen.findByRole("button", { name: "Delete marketplace" })
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: /^Actions for/ })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Sync now" })
  ).not.toBeInTheDocument();
});

test("outside the admin panel a plugin manager gets no requests page", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins?requests=");
  const fetchMock = mockFetch({
    "/api/plugins": { builtins: [], customs: [plugin("mine", "my-kit")] },
    "/api/marketplaces": { marketplaces: [] },
  });
  render(<CustomizePluginsPage />);

  expect(await screen.findByText("my-kit")).toBeVisible();
  expect(
    screen.queryByRole("table", { name: "Publish Requests" })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: /^Requests/ })
  ).not.toBeInTheDocument();
  expect(
    fetchMock.mock.calls.some(([url]) => url === "/api/plugins/review-requests")
  ).toBe(false);
});

test("the marketplaces stay reachable when the plugins fail to load", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  mockFetch({
    "/api/plugins": () => new Response(null, { status: 500 }),
    "/api/marketplaces": { marketplaces: [summaryFixture()] },
  });
  render(<CustomizePluginsPage />);

  expect(
    await screen.findByText("Could not load your plugins.")
  ).toBeInTheDocument();
  await setupUser().click(screen.getByRole("button", { name: "Add" }));
  expect(
    await screen.findByRole("menuitem", { name: /Manage marketplaces/ })
  ).toBeInTheDocument();
});

test("a sync that changes a marketplace refreshes the plugins once", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins?marketplaces=");
  let synced = false;
  const fetchMock = mockFetch({
    "/api/plugins": { builtins: [], customs: [] },
    "/api/marketplaces": () => ({
      marketplaces: [summaryFixture({ plugin_count: synced ? 3 : 2 })],
    }),
    [`POST /api/marketplaces/${MARKETPLACE_ID}/sync`]: () => {
      synced = true;
      return detailFixture();
    },
  });
  const skillFetches = () =>
    fetchMock.mock.calls.filter(([url]) => url === "/api/plugins").length;
  render(<CustomizePluginsPage />);

  await screen.findByRole("table", { name: "Marketplaces" });
  const before = skillFetches();
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  await user.click(
    screen.getByRole("button", { name: /^Actions for acme\/plugins/ })
  );
  await user.click(await screen.findByRole("menuitem", { name: /Sync now/ }));
  await screen.findByText(/3 plugins/);
  // Every subscriber refreshes in the same effect pass, so the first refetch
  // means all of them ran.
  await waitFor(() => expect(skillFetches()).toBeGreaterThan(before));
  expect(skillFetches()).toBe(before + 1);
});

test("plugins the user has not added are From your organization, or From your marketplaces with their repository, in that order", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  const other = { id: "other", email: "other@example.com" };
  mockFetch({
    "/api/plugins": {
      builtins: [],
      customs: [
        plugin("lib", "library-kit", {
          owner: other,
          enabled: false,
          marketplace: ORGANIZATION_LIBRARY,
        }),
        plugin("acme", "acme-kit", {
          owner: null,
          enabled: false,
          marketplace: githubMarketplace({
            id: "m-acme",
            name: "acme-tools",
            repository: "acme/tools",
          }),
        }),
        plugin("on", "on-kit", {
          owner: other,
          marketplace: ORGANIZATION_LIBRARY,
        }),
      ],
    },
  });
  render(<CustomizePluginsPage />);

  const organization = await screen.findByRole("region", {
    name: placementCopy.sections.organization,
  });
  expect(
    within(organization)
      .getAllByRole("link")
      .map((link) => link.textContent)
  ).toEqual(["library-kit"]);
  const marketplaces = screen.getByRole("region", {
    name: placementCopy.sections.marketplaces,
  });
  // The heading cannot say which marketplace, so the row does.
  expect(within(marketplaces).getByText("acme-kit")).toBeVisible();
  // Show all always opens the page grouped by marketplace; other sections
  // show it past eight rows.
  expect(
    within(marketplaces).getByRole("link", { name: placementCopy.showAll })
  ).toHaveAttribute("href", "/app/customize/plugins?section=marketplaces");
  expect(
    within(organization).queryByRole("link", { name: placementCopy.showAll })
  ).not.toBeInTheDocument();
  expect(within(marketplaces).getByText("From acme/tools")).toBeVisible();
  expect(
    screen
      .getAllByRole("region")
      .map((region) => region.getAttribute("aria-label"))
  ).toEqual([
    "Your plugins",
    placementCopy.sections.organization,
    placementCopy.sections.marketplaces,
  ]);
  // The heading only.
  expect(
    within(organization).getAllByText(placementCopy.source.organization)
  ).toHaveLength(1);
  const yours = screen.getByRole("region", { name: "Your plugins" });
  expect(within(yours).getByText("on-kit")).toBeInTheDocument();
  expect(
    within(yours).getByText(placementCopy.source.organization)
  ).toBeVisible();
});

test("From your marketplaces opens to a section per marketplace, and each to the marketplace's own page", async () => {
  const company = githubMarketplace({
    id: "m-acme",
    name: "acme-tools",
    repository: "acme/tools",
  });
  const personal = githubMarketplace({
    id: "m-mine",
    name: "aardvark-tools",
    repository: "me/tools",
    personal: true,
  });
  const customs = [
    plugin("mine", "my-kit", { enabled: false, marketplace: personal }),
    plugin("acme", "acme-kit", {
      owner: null,
      enabled: false,
      marketplace: company,
    }),
  ];
  window.history.replaceState(
    null,
    "",
    "/app/customize/plugins?section=marketplaces"
  );
  mockFetch({ "/api/plugins": { builtins: [], customs } });
  render(<CustomizePluginsPage />);

  await screen.findByRole("region", { name: "acme-tools" });
  expect(
    screen
      .getAllByRole("region")
      .map((region) => region.getAttribute("aria-label"))
  ).toEqual(["acme-tools", "aardvark-tools (personal)"]);
  expect(screen.queryByText("From acme/tools")).not.toBeInTheDocument();
  // A marketplace with eight rows or fewer shows all of them, with no Show all.
  expect(
    screen.queryByRole("link", { name: placementCopy.showAll })
  ).not.toBeInTheDocument();
  cleanup();

  window.history.replaceState(
    null,
    "",
    "/app/customize/plugins?section=marketplaces&marketplace=m-mine"
  );
  mockFetch({ "/api/plugins": { builtins: [], customs } });
  render(<CustomizePluginsPage />);
  expect(
    await screen.findByRole("heading", {
      name: "aardvark-tools (personal)",
      level: 1,
    })
  ).toBeVisible();
  expect(
    screen.getByRole("link", { name: placementCopy.sections.marketplaces })
  ).toHaveAttribute("href", "/app/customize/plugins?section=marketplaces");
  expect(screen.getByRole("link", { name: "my-kit" })).toBeVisible();
  expect(screen.queryByText("acme-kit")).not.toBeInTheDocument();
});

test("a plugin's line starts with what it holds", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  mockFetch({
    "/api/plugins": {
      builtins: [],
      customs: [
        plugin("kit", "finance-kit", {
          user_permission: "OWNER",
          is_personal: true,
          plugin: {
            manifest: null,
            needs: [],
            hooks: [
              {
                event: "SessionStart",
                matcher: null,
                type: "command",
                command: "echo hi",
                arguments: null,
                timeout_seconds: null,
                block_on_failure: false,
                unsupported_reason: null,
                supported: true,
              },
            ],
            skills: [
              { path: "skills/plan", name: "plan", description: "" },
              { path: "skills/close", name: "close", description: "" },
            ],
          },
        }),
      ],
    },
  });
  render(<CustomizePluginsPage />);

  expect(await screen.findByText("2 skills · 1 hook · By you")).toBeVisible();
});

test("+ adds a plugin and opens the turn-on dialog for a need not met, where a member connects it; Remove is in its menu", async () => {
  mockManager = false;
  window.history.replaceState(null, "", "/app/customize/plugins");
  const kit = plugin("kit", "finance-kit", {
    owner: { id: "other", email: "other@example.com" },
    enabled: false,
    marketplace: ORGANIZATION_LIBRARY,
    plugin: {
      manifest: null,
      hooks: [],
      skills: [],
      needs: [
        {
          kind: "mcp",
          name: "Linear",
          url: "https://mcp.linear.app/mcp",
          transport: "http",
          state: "not_available",
          reason: "not_set_up",
          integration_id: null,
          catalog_key: "linear",
          can_set_up: true,
          can_set_up_personally: true,
          supported: true,
        },
      ],
    },
  });
  let enabled = false;
  const fetchMock = mockFetch({
    "/api/plugins": () => ({
      builtins: [],
      customs: [{ ...kit, enabled }],
    }),
    "/api/plugins/kit": () => ({ ...kit, enabled }),
    "/api/integrations": [],
    "PUT /api/plugins/kit/enabled": (init?: RequestInit) => {
      enabled = (JSON.parse(String(init?.body)) as { enabled: boolean })
        .enabled;
      return { ...kit, enabled };
    },
  });
  render(<CustomizePluginsPage />);
  const user = setupUser();

  const organization = await screen.findByRole("region", {
    name: placementCopy.sections.organization,
  });
  await user.click(
    within(organization).getByRole("button", { name: "Enable finance-kit" })
  );
  const dialog = await screen.findByRole("dialog");
  expect(
    within(dialog).getByText(
      messages.plugins.turnOn.title.replace("{name}", "finance-kit")
    )
  ).toBeInTheDocument();
  const linear = await within(dialog).findByRole("row", { name: /^Linear / });
  expect(within(linear).getByText("Not connected")).toBeInTheDocument();
  expect(
    within(linear).getByRole("button", { name: /Connect/ })
  ).toBeInTheDocument();
  expect(
    within(linear).queryByRole("button", { name: "Set up Linear" })
  ).not.toBeInTheDocument();
  await user.click(
    within(dialog).getByRole("button", { name: messages.plugins.turnOn.done })
  );
  await waitFor(() =>
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument()
  );

  const yours = await screen.findByRole("region", { name: "Your plugins" });
  expect(within(yours).getByText(/Needs Linear/)).toBeVisible();
  await user.click(
    within(yours).getByRole("button", { name: "More actions for finance-kit" })
  );
  await user.click(await screen.findByRole("menuitem", { name: /Disable/ }));
  await waitFor(() =>
    expect(
      fetchMock.mock.calls.filter(
        ([url, init]) =>
          url === "/api/plugins/kit/enabled" && init?.method === "PUT"
      )
    ).toHaveLength(2)
  );
});

test("a marketplace plugin's menu says Manage or View marketplace by permission and opens the marketplace's page", async () => {
  mockManager = false;
  window.history.replaceState(null, "", "/app/customize/plugins");
  const synced = (id: string, name: string, marketplace: string) =>
    plugin(id, name, {
      owner: null,
      marketplace: githubMarketplace({ id: marketplace, repository: name }),
    });
  mockFetch({
    "/api/plugins": {
      builtins: [],
      customs: [
        synced("mine", "mine-kit", "m-mine"),
        synced("theirs", "theirs-kit", "m-theirs"),
      ],
    },
    "/api/marketplaces": {
      marketplaces: [
        summaryFixture({ id: "m-mine", can_manage: true }),
        summaryFixture({ id: "m-theirs", can_manage: false }),
      ],
    },
  });
  render(<CustomizePluginsPage />);
  const user = setupUser();

  await user.click(
    await screen.findByRole("button", { name: "More actions for theirs-kit" })
  );
  expect(
    await screen.findByRole("menuitem", {
      name: placementCopy.links.viewMarketplace,
    })
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("menuitem", {
      name: placementCopy.links.manageMarketplace,
    })
  ).not.toBeInTheDocument();
  await user.keyboard("{Escape}");

  await user.click(
    screen.getByRole("button", { name: "More actions for mine-kit" })
  );
  await user.click(
    await screen.findByRole("menuitem", {
      name: placementCopy.links.manageMarketplace,
    })
  );
  expect(window.location.search).toBe("?marketplaces=m-mine");
});

test("an organization plugin's menu opens its admin entry for an admin", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  mockFetch({
    "/api/plugins": {
      builtins: [],
      customs: [
        plugin("lib", "library-kit", {
          owner: { id: "other", email: "other@example.com" },
          marketplace: ORGANIZATION_LIBRARY,
        }),
      ],
    },
  });
  render(<CustomizePluginsPage />);
  const user = setupUser();

  await user.click(
    await screen.findByRole("button", { name: "More actions for library-kit" })
  );
  await user.click(
    await screen.findByRole("menuitem", {
      name: messages.customize.detail.header.manageInAdmin,
    })
  );
  expect(window.location.pathname).toBe("/admin/plugins/lib");
});

test("with no plugin given to the user, the page shows the empty state, not no matches", async () => {
  mockManager = false;
  window.history.replaceState(null, "", "/app/customize/plugins");
  mockFetch({
    "/api/plugins": {
      builtins: [],
      customs: [
        customFixture({
          id: "blocked",
          kind: "plugin",
          user_permission: "VIEWER",
          enabled: false,
          can_toggle: false,
          member_visible: false,
        }),
      ],
    },
    "/api/marketplaces": { marketplaces: [] },
  });
  render(<CustomizePluginsPage />);

  const copy = messages.customize.plugins;
  expect(await screen.findByText(copy.empty.title)).toBeVisible();
  expect(screen.queryByText(copy.noMatches.title)).not.toBeInTheDocument();
});

describe("admin page", () => {
  test("the admin marketplaces page links back to Plugins, as Requests and Policy do, with no trail", async () => {
    window.history.replaceState(null, "", "/admin/plugins?marketplaces=");
    mockFetch({
      "/api/plugins": { builtins: [], customs: [] },
      "/api/marketplaces": { marketplaces: [summaryFixture()] },
    });
    render(<CustomizePluginsPage />);

    const title = await screen.findByLabelText("admin-page-title");
    expect(within(title).queryByRole("link")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Plugins/ })).toHaveAttribute(
      "href",
      "/admin/plugins"
    );
  });

  test("the header reads Requests, Marketplaces, Policy, then Add", async () => {
    window.history.replaceState(null, "", "/admin/plugins");
    mockFetch({
      "/api/plugins": { builtins: [], customs: [] },
      "/api/marketplaces": { marketplaces: [summaryFixture()] },
    });
    render(<CustomizePluginsPage />);

    const marketplaces = await screen.findByRole("button", {
      name: "Manage marketplaces",
    });
    const requests = screen.getByRole("button", { name: /Requests/ });
    const policy = screen.getByRole("button", { name: /Policy/ });
    const follows = (a: HTMLElement, b: HTMLElement) =>
      (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0;
    expect(follows(requests, marketplaces)).toBe(true);
    expect(follows(marketplaces, policy)).toBe(true);
  });

  test("lists every plugin, leaves skills out and opens plugins in the admin drawer", async () => {
    window.history.replaceState(null, "", "/admin/plugins");
    mockFetch({
      "/api/plugins": {
        builtins: [],
        customs: [
          plugin("11111111-1111-4111-8111-111111111111", "my-kit"),
          plugin("theirs", "their-kit", {
            owner: { id: "other", email: "other@example.com" },
            member_visible: false,
          }),
          plugin("lone", "lone-skill", { kind: "skill" }),
        ],
      },
      "/api/marketplaces": { marketplaces: [summaryFixture()] },
    });
    render(<CustomizePluginsPage />);

    expect(await screen.findByText("my-kit")).toBeInTheDocument();
    expect(screen.getByText("their-kit")).toBeInTheDocument();
    expect(screen.queryByText("lone-skill")).not.toBeInTheDocument();
    expect(
      await screen.findByRole("button", { name: "Manage marketplaces" })
    ).toBeInTheDocument();

    await setupUser().click(screen.getByRole("row", { name: "Open my-kit" }));
    await waitFor(() =>
      expect(window.location.pathname).toBe(
        "/admin/plugins/11111111-1111-4111-8111-111111111111"
      )
    );
  });

  test("the page wires in the admin table's source filter", async () => {
    window.history.replaceState(null, "", "/admin/plugins");
    mockFetch({
      "/api/plugins": {
        builtins: [],
        customs: [
          plugin("mine", "my-kit", { marketplace: userUploads("user-me") }),
          plugin("pub", "pub-kit", { marketplace: ORGANIZATION_LIBRARY }),
          plugin("synced", "synced-kit", {
            owner: null,
            marketplace: githubMarketplace(),
          }),
        ],
      },
      "/api/marketplaces": { marketplaces: [] },
    });
    render(<CustomizePluginsPage />);
    const user = setupUser();
    const shown = () =>
      ["my-kit", "pub-kit", "synced-kit"].filter(
        (name) => screen.queryByRole("row", { name: `Open ${name}` }) !== null
      );

    await screen.findByRole("row", { name: "Open my-kit" });
    const pick = async (option: string) => {
      await user.click(
        screen.getByRole("combobox", { name: "Filter by marketplace" })
      );
      await user.click(screen.getByRole("option", { name: option }));
    };
    await pick("acme/plugins");
    expect(shown()).toEqual(["synced-kit"]);
  });

  test("with no GitHub marketplace, Marketplaces lists the other sources and opens one in the table", async () => {
    window.history.replaceState(null, "", "/admin/plugins");
    mockFetch({
      "/api/plugins": {
        builtins: [
          builtinFixture({ id: "research", name: "research", kind: "plugin" }),
        ],
        customs: [
          plugin("mine", "my-kit", { marketplace: userUploads("user-me") }),
          plugin("pub", "pub-kit", { marketplace: ORGANIZATION_LIBRARY }),
          plugin("pub-2", "plan-kit", { marketplace: ORGANIZATION_LIBRARY }),
        ],
      },
      "/api/marketplaces": { marketplaces: [] },
      "/api/plugins/organization-library/default-access": {
        installation_policy: "AVAILABLE",
      },
    });
    render(<CustomizePluginsPage />);
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });

    await user.click(
      await screen.findByRole("button", { name: "Manage marketplaces" })
    );
    const table = await screen.findByRole("table", { name: "Marketplaces" });
    const count = (name: string) =>
      within(within(table).getByText(name).closest("tr") ?? table).getByText(
        /^\d+ plugins?$/
      ).textContent;
    expect(count("Organization library")).toBe("2 plugins");
    expect(count("Made by members")).toBe("1 plugin");
    expect(count("Onyx library")).toBe("1 plugin");

    await user.click(
      screen.getByRole("row", {
        name: "View the plugins of Organization library",
      })
    );
    expect(
      await screen.findByRole("row", { name: "Open pub-kit" })
    ).toBeVisible();
    expect(screen.getByRole("row", { name: "Open plan-kit" })).toBeVisible();
    expect(
      screen.queryByRole("row", { name: "Open my-kit" })
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("combobox", { name: "Filter by marketplace" })
    ).toHaveValue("Organization library");
  });

  test("a plugin manager opens the publish requests and the policy from the header", async () => {
    window.history.replaceState(null, "", "/admin/plugins");
    mockFetch({
      "/api/plugins": { builtins: [], customs: [plugin("mine", "my-kit")] },
      "/api/marketplaces": { marketplaces: [] },
      "/api/plugins/review-requests": [
        {
          skill_id: "mine",
          name: "my-kit",
          version_id: "version-1",
          version_number: 1,
          published_version_number: null,
          author_email: "me@example.com",
          version_created_at: "2026-11-01T10:00:00Z",
        },
      ],
      "/api/plugins/organization-library/default-access": {
        installation_policy: "AVAILABLE",
      },
    });
    const { unmount } = render(<CustomizePluginsPage />);
    const user = setupUser();

    // The button counts the requests that wait.
    await user.click(
      await screen.findByRole("button", { name: "Requests (1)" })
    );
    expect(window.location.search).toBe("?requests=");
    expect(
      await screen.findByRole("table", { name: "Publish Requests" })
    ).toBeVisible();
    unmount();

    window.history.replaceState(null, "", "/admin/plugins");
    render(<CustomizePluginsPage />);
    await user.click(await screen.findByRole("button", { name: "Policy" }));
    expect(window.location.search).toBe("?policy=");
    expect(
      await screen.findByRole("heading", { level: 1, name: /^Policy/ })
    ).toBeVisible();
  });

  test("with no request that waits, the button reads Requests", async () => {
    window.history.replaceState(null, "", "/admin/plugins");
    mockFetch({
      "/api/plugins": { builtins: [], customs: [plugin("mine", "my-kit")] },
      "/api/marketplaces": { marketplaces: [] },
      "/api/plugins/review-requests": [],
    });
    render(<CustomizePluginsPage />);

    expect(
      await screen.findByRole("button", { name: "Requests" })
    ).toBeVisible();
  });

  test("a plugin manager sees the users of each plugin", async () => {
    window.history.replaceState(null, "", "/admin/plugins");
    mockFetch({
      "/api/plugins": { builtins: [], customs: [plugin("mine", "my-kit")] },
      "/api/marketplaces": { marketplaces: [] },
      "/api/plugins/review-requests": [],
      "/api/plugins/usage": [{ plugin_id: "mine", users: 7 }],
    });
    render(<CustomizePluginsPage />);

    const row = await screen.findByRole("row", { name: "Open my-kit" });
    expect(
      await screen.findByRole("columnheader", { name: /Users \(30d\)/ })
    ).toBeVisible();
    expect(within(row).getByText("7")).toBeVisible();
    expect(
      screen.queryByText("Could not load the number of users of each plugin.")
    ).not.toBeInTheDocument();
  });

  test("a failed load of the users says so above the table", async () => {
    window.history.replaceState(null, "", "/admin/plugins");
    mockFetch({
      "/api/plugins": { builtins: [], customs: [plugin("mine", "my-kit")] },
      "/api/marketplaces": { marketplaces: [] },
      "/api/plugins/review-requests": [],
      "/api/plugins/usage": new Response(JSON.stringify({ detail: "Down." }), {
        status: 500,
      }),
    });
    render(<CustomizePluginsPage />);

    expect(
      await screen.findByText(
        "Could not load the number of users of each plugin."
      )
    ).toBeVisible();
    expect(screen.getByRole("row", { name: "Open my-kit" })).toBeVisible();
    expect(
      screen.queryByRole("columnheader", { name: /Users \(30d\)/ })
    ).not.toBeInTheDocument();
  });

  test("a user who is no organization-wide plugin manager gets no requests or policy page", async () => {
    mockManager = false;
    window.history.replaceState(null, "", "/admin/plugins?requests=");
    const fetchMock = mockFetch({
      "/api/plugins": { builtins: [], customs: [plugin("mine", "my-kit")] },
      "/api/marketplaces": { marketplaces: [] },
    });
    render(<CustomizePluginsPage />);

    // A saved link falls back to the list.
    expect(
      await screen.findByRole("row", { name: "Open my-kit" })
    ).toBeVisible();
    for (const name of [/^Requests/, "Policy"])
      expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
    expect(
      fetchMock.mock.calls.some(
        ([url]) => url === "/api/plugins/review-requests"
      )
    ).toBe(false);
  });

  test("a filter that leaves no row offers to clear the search and the filters", async () => {
    window.history.replaceState(null, "", "/admin/plugins");
    mockFetch({
      "/api/plugins": {
        builtins: [],
        customs: [
          plugin("pub", "pub-kit", { marketplace: ORGANIZATION_LIBRARY }),
        ],
      },
      "/api/marketplaces": { marketplaces: [] },
    });
    render(<CustomizePluginsPage />);
    const user = setupUser();
    await screen.findByRole("row", { name: "Open pub-kit" });

    await user.click(
      screen.getByRole("combobox", { name: "Filter by audience" })
    );
    await user.click(screen.getByRole("option", { name: "Only the owner" }));
    expect(
      screen.queryByRole("row", { name: "Open pub-kit" })
    ).not.toBeInTheDocument();

    await user.click(
      screen.getByRole("button", { name: "Clear search and filters" })
    );
    expect(screen.getByRole("row", { name: "Open pub-kit" })).toBeVisible();
  });

  test("keeps the source and group filters after a plugin's page shows", async () => {
    window.history.replaceState(null, "", "/admin/plugins");
    const sales = {
      group_id: 4,
      group_name: "Sales",
      permission: null,
      installation_policy: "AVAILABLE" as const,
    };
    const opened = "11111111-1111-4111-8111-111111111111";
    mockFetch({
      "/api/plugins": {
        builtins: [],
        customs: [
          plugin(opened, "sales-kit", {
            marketplace: ORGANIZATION_LIBRARY,
            group_summaries: [sales],
          }),
          plugin("pub", "pub-kit", { marketplace: ORGANIZATION_LIBRARY }),
          plugin("mine", "my-kit", {
            marketplace: userUploads("user-me"),
            group_summaries: [sales],
          }),
        ],
      },
      "/api/marketplaces": { marketplaces: [] },
    });
    const { rerender } = render(<CustomizePluginsPage />);
    const user = setupUser();
    const shown = () =>
      ["sales-kit", "pub-kit", "my-kit"].filter(
        (name) => screen.queryByRole("row", { name: `Open ${name}` }) !== null
      );
    await screen.findByRole("row", { name: "Open my-kit" });
    await user.click(
      screen.getByRole("combobox", { name: "Filter by marketplace" })
    );
    await user.click(
      screen.getByRole("option", { name: /^Organization library/ })
    );
    await user.click(screen.getByRole("combobox", { name: "Filter by group" }));
    await user.click(screen.getByRole("option", { name: "Sales" }));
    expect(shown()).toEqual(["sales-kit"]);

    mockParams = { pluginId: opened };
    rerender(<CustomizePluginsPage />);
    expect(screen.getByText(`Plugin page ${opened}`)).toBeInTheDocument();
    mockParams = {};
    rerender(<CustomizePluginsPage />);

    expect(shown()).toEqual(["sales-kit"]);
    expect(
      screen.getByRole("combobox", { name: "Filter by marketplace" })
    ).toHaveValue("Organization library");
    expect(
      screen.getByRole("combobox", { name: "Filter by group" })
    ).toHaveValue("Sales");
  });

  test("uninstalls the selected plugins in one bulk request after the confirm", async () => {
    window.history.replaceState(null, "", "/admin/plugins");
    const fetchMock = mockFetch({
      "/api/plugins": {
        builtins: [],
        customs: [
          plugin("a", "alpha-kit", { user_permission: "OWNER" }),
          plugin("b", "beta-kit", { user_permission: "EDITOR" }),
          plugin("c", "gamma-kit", { user_permission: "OWNER" }),
        ],
      },
      "/api/marketplaces": { marketplaces: [] },
      "POST /api/plugins/bulk": { succeeded: ["a", "b"], failed: [] },
    });
    render(<CustomizePluginsPage />);
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });

    await user.click(
      await screen.findByRole("checkbox", { name: "Select alpha-kit" })
    );
    await user.click(screen.getByRole("checkbox", { name: "Select beta-kit" }));
    expect(screen.getByText("2 selected")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "More actions" }));
    await user.click(await screen.findByRole("menuitem", { name: "Delete" }));

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Delete 2 plugins?")).toBeVisible();
    const list = within(dialog).getByRole("list");
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));

    await waitFor(() =>
      expect(requestBody(fetchMock, "POST", "/api/plugins/bulk")).toEqual({
        action: "delete",
        skill_ids: ["a", "b"],
      })
    );
    await waitFor(() =>
      expect(screen.queryByText("2 selected")).not.toBeInTheDocument()
    );
  });

  test("a failed list refresh hides the bulk actions of the selection", async () => {
    window.history.replaceState(null, "", "/admin/plugins");
    let listCalls = 0;
    mockFetch({
      "/api/plugins": () =>
        ++listCalls === 1
          ? {
              builtins: [],
              customs: [plugin("a", "alpha-kit", { user_permission: "OWNER" })],
            }
          : new Response(null, { status: 500 }),
      "/api/marketplaces": { marketplaces: [] },
      "POST /api/plugins/bulk": {
        succeeded: [],
        failed: [{ skill_id: "a", detail: "in use" }],
      },
    });
    render(<CustomizePluginsPage />);
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });

    await user.click(
      await screen.findByRole("checkbox", { name: "Select alpha-kit" })
    );
    await user.click(screen.getByRole("button", { name: "More actions" }));
    await user.click(await screen.findByRole("menuitem", { name: "Delete" }));
    await user.click(
      within(await screen.findByRole("dialog")).getByRole("button", {
        name: "Delete",
      })
    );

    expect(
      await screen.findByText("Could not load your plugins.")
    ).toBeInTheDocument();
    expect(screen.queryByText("1 selected")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "More actions" })
    ).not.toBeInTheDocument();
  });

  test("a plugin the admin cannot manage cannot be selected", async () => {
    window.history.replaceState(null, "", "/admin/plugins");
    mockFetch({
      "/api/plugins": {
        builtins: [],
        customs: [
          plugin("mine", "my-kit", { user_permission: "OWNER" }),
          plugin("viewed", "viewed-kit", { user_permission: "VIEWER" }),
        ],
      },
      "/api/marketplaces": { marketplaces: [] },
    });
    render(<CustomizePluginsPage />);

    const viewed = await screen.findByRole("checkbox", {
      name: "Select viewed-kit",
    });
    expect(viewed).toHaveAttribute("aria-disabled", "true");
    expect(viewed).toHaveAccessibleDescription(
      "You can only change plugins you own or can edit."
    );
    await setupUser().click(
      screen.getByRole("checkbox", { name: "Select all" })
    );
    expect(screen.getByText("1 selected")).toBeInTheDocument();
    expect(
      screen.getByRole("checkbox", { name: "Select my-kit" })
    ).toBeChecked();
    expect(
      screen.getByRole("checkbox", { name: "Select viewed-kit" })
    ).not.toBeChecked();
  });

  test("bulk Share skips a personal marketplace's plugin and publishing a synced one", async () => {
    window.history.replaceState(null, "", "/admin/plugins");
    const marketplace = {
      name: "anthropic-agent-skills",
      kind: "github" as const,
      repository: "anthropics/skills",
    };
    mockFetch({
      "/api/plugins": {
        builtins: [],
        customs: [
          plugin("personal", "personal-kit", {
            user_permission: "OWNER",
            content_locked: true,
            marketplace: { ...marketplace, id: "m-personal", personal: true },
          }),
          plugin("company", "company-kit", {
            user_permission: "OWNER",
            content_locked: true,
            marketplace: { ...marketplace, id: "m-company", personal: false },
          }),
        ],
      },
      "/api/marketplaces": { marketplaces: [] },
    });
    render(<CustomizePluginsPage />);
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });

    await user.click(
      await screen.findByRole("checkbox", { name: "Select personal-kit" })
    );
    await user.click(screen.getByRole("button", { name: "More actions" }));
    expect(
      screen.getByRole("menuitem", { name: "Edit sharing" })
    ).toHaveAttribute("aria-disabled", "true");
    await user.keyboard("{Escape}");

    await user.click(
      screen.getByRole("checkbox", { name: "Select personal-kit" })
    );
    await user.click(
      screen.getByRole("checkbox", { name: "Select company-kit" })
    );
    await user.click(screen.getByRole("button", { name: "More actions" }));
    await user.click(screen.getByRole("menuitem", { name: "Edit sharing" }));
    expect(
      await screen.findByRole("button", { name: "Who can access" })
    ).toBeDisabled();
  });
});

test("a search finds a plugin by its skills' descriptions", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins?q=budget");
  mockFetch({
    "/api/plugins": {
      builtins: [],
      customs: [
        plugin("kit", "finance-kit", {
          plugin: {
            manifest: null,
            needs: [],
            hooks: [],
            skills: [
              {
                path: "skills/plan",
                name: "plan",
                description: "Plan the budget",
              },
            ],
          },
        }),
        plugin("other", "notes-kit"),
      ],
    },
  });
  render(<CustomizePluginsPage />);

  expect(await screen.findByText("finance-kit")).toBeInTheDocument();
  expect(screen.queryByText("notes-kit")).not.toBeInTheDocument();
});

test("the marketplaces page's link back to Plugins returns to the search", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  mockFetch({
    "/api/plugins": { builtins: [], customs: [plugin("kit", "finance-kit")] },
    "/api/marketplaces": {
      marketplaces: [summaryFixture({ scope: "company" })],
    },
  });
  render(<CustomizePluginsPage />);
  const user = setupUser();
  await user.type(await screen.findByRole("searchbox"), "finance");

  await user.click(screen.getByRole("button", { name: "Add" }));
  await user.click(
    await screen.findByRole("menuitem", { name: /Manage marketplaces/ })
  );

  expect(await screen.findByRole("link", { name: "Plugins" })).toHaveAttribute(
    "href",
    "/app/customize/plugins?q=finance"
  );
});

test("a built-in plugin is in Your plugins and always on, and a one-skill built-in is left out", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  mockFetch({
    "/api/plugins": {
      builtins: [
        builtinFixture({
          id: "research",
          name: "deep-research",
          kind: "plugin",
        }),
        builtinFixture({ id: "pptx", name: "pptx" }),
      ],
      customs: [],
    },
  });
  render(<CustomizePluginsPage />);

  const yours = await screen.findByRole("region", { name: "Your plugins" });
  expect(within(yours).getByText("deep-research")).toBeInTheDocument();
  expect(within(yours).getByText("From Onyx · Always on")).toBeVisible();
  expect(
    within(yours).queryByRole("button", { name: "Enable deep-research" })
  ).not.toBeInTheDocument();
  expect(screen.queryByText("pptx")).not.toBeInTheDocument();
  expect(
    screen.queryByText(messages.customize.plugins.empty.title)
  ).not.toBeInTheDocument();
});

test("the Add menu says Manage marketplaces to a plugin manager before any marketplace exists", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  mockFetch({
    "/api/plugins": { builtins: [], customs: [plugin("kit", "my-kit")] },
    "/api/marketplaces": { marketplaces: [] },
  });
  render(<CustomizePluginsPage />);

  const user = setupUser();
  await user.click(await screen.findByRole("button", { name: "Add" }));
  expect(
    await screen.findByRole("menuitem", {
      name: messages.customize.plugins.manageMarketplaces,
    })
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("menuitem", {
      name: messages.customize.plugins.viewMarketplaces,
    })
  ).not.toBeInTheDocument();
});

test("the Add menu says View marketplaces to a user who can manage none of them", async () => {
  mockManager = false;
  mockCreator = true;
  window.history.replaceState(null, "", "/app/customize/plugins");
  mockFetch({
    "/api/plugins": { builtins: [], customs: [plugin("kit", "my-kit")] },
    "/api/marketplaces": {
      marketplaces: [summaryFixture({ scope: "company", can_manage: false })],
    },
  });
  render(<CustomizePluginsPage />);

  const user = setupUser();
  await user.click(await screen.findByRole("button", { name: "Add" }));
  expect(
    await screen.findByRole("menuitem", {
      name: messages.customize.plugins.viewMarketplaces,
    })
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("menuitem", {
      name: messages.customize.plugins.manageMarketplaces,
    })
  ).not.toBeInTheDocument();
});

test("the marketplaces page with no marketplace shows an empty state, not an empty table", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins?marketplaces=");
  mockFetch({
    "/api/plugins": { builtins: [], customs: [plugin("kit", "my-kit")] },
    "/api/marketplaces": { marketplaces: [] },
  });
  render(<CustomizePluginsPage />);

  const copy = messages.plugins.marketplaces.empty;
  expect(await screen.findByText(copy.title)).toBeVisible();
  expect(screen.getByText(copy.description)).toBeVisible();
  expect(
    screen.queryByRole("table", { name: "Marketplaces" })
  ).not.toBeInTheDocument();
});

test("the page of an empty section shows the empty state", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins?section=onyx");
  mockFetch({
    "/api/plugins": { builtins: [], customs: [plugin("kit", "my-kit")] },
  });
  render(<CustomizePluginsPage />);

  expect(await screen.findByText(placementCopy.sectionEmpty)).toBeVisible();
  expect(screen.queryByText("my-kit")).not.toBeInTheDocument();
});

test("Move to organization in a row's menu opens the share dialog ready to publish", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  const own = plugin("kit", "my-kit", {
    user_permission: "OWNER",
    is_personal: true,
    public_permission: null,
    current_version_id: "version-1",
    current_version_number: 1,
  });
  mockFetch({
    "/api/plugins": { builtins: [], customs: [own] },
    "/api/plugins/kit/share": own,
  });
  render(<CustomizePluginsPage />);
  const user = setupUser();

  await user.click(
    await screen.findByRole("button", { name: "More actions for my-kit" })
  );
  await user.click(
    await screen.findByRole("menuitem", {
      name: messages.skills.modals.share.moveButton.label,
    })
  );
  const dialog = await screen.findByRole("dialog", {
    name: "Move my-kit to your organization",
  });
  expect(
    await within(dialog).findByText(
      messages.skills.modals.share.publishWarning.title
    )
  ).toBeVisible();
});

test("a Required plugin's menu ends with a disabled Disable that says the organization requires it", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  mockFetch({
    "/api/plugins": {
      builtins: [],
      customs: [
        plugin("req", "sales-kit", {
          owner: null,
          required_for_user: true,
          can_toggle: false,
        }),
      ],
    },
  });
  render(<CustomizePluginsPage />);
  const user = setupUser();
  await user.click(
    await screen.findByRole("button", { name: "More actions for sales-kit" })
  );
  const disable = screen.getAllByRole("menuitem").at(-1);
  expect(disable).toHaveTextContent("Disable");
  expect(disable).toHaveAttribute("aria-disabled", "true");
  if (!disable) throw new Error("No item");
  await user.hover(disable);
  expect(
    (
      await screen.findAllByText(
        "This plugin is required by your organization."
      )
    )[0]
  ).toBeInTheDocument();
});

test("a marketplace link whose id is malformed says it is not available", async () => {
  window.history.replaceState(
    null,
    "",
    "/app/customize/plugins?marketplaces=bad"
  );
  mockFetch({
    "/api/plugins": { builtins: [], customs: [] },
    "/api/marketplaces": { marketplaces: [] },
    "/api/marketplaces/bad": new Response(
      JSON.stringify({ detail: "invalid id" }),
      { status: 422 }
    ),
  });
  render(<CustomizePluginsPage />);
  expect(
    await screen.findByText(
      "This item is not available to you, or it was removed."
    )
  ).toBeVisible();
});

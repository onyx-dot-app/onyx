import { PointerEventsCheckLevel } from "@testing-library/user-event";
import {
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
// member.
let mockManager = true;
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({
    isGlobalHolder: mockManager,
    isScopedManager: false,
  }),
}));
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({
    user: { id: "user-me", email: "me@example.com" },
    isAdmin: mockManager,
  }),
}));

afterEach(() => {
  mockManager = true;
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
    screen.getByText(messages.customize.detail.status.invalid)
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: /broken-kit/ })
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

test("Manage marketplaces opens the marketplaces page, which links back to Plugins", async () => {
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
  await user.click(
    await screen.findByRole("button", { name: "Manage marketplaces" })
  );
  expect(window.location.search).toBe("?marketplaces=");
  expect(await screen.findByRole("link", { name: "Plugins" })).toHaveAttribute(
    "href",
    "/app/customize/plugins"
  );
  // The link is above the title, and the title row is not a trail.
  expect(
    within(screen.getByLabelText("admin-page-title")).queryByRole("link")
  ).not.toBeInTheDocument();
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
  // The add page links back to the marketplaces, not to Plugins.
  expect(screen.getByRole("link", { name: "Marketplaces" })).toHaveAttribute(
    "href",
    "/app/customize/plugins?marketplaces="
  );
  expect(
    screen.queryByRole("link", { name: "Plugins" })
  ).not.toBeInTheDocument();
});

test("the Add menu opens the add marketplace page and has no Create a skill", async () => {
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
  expect(
    screen.queryByRole("menuitem", { name: /Create a skill/ })
  ).not.toBeInTheDocument();
  await user.click(
    await screen.findByRole("menuitem", { name: /Add marketplace/ })
  );
  expect(window.location.search).toBe("?marketplaces=new");
  expect(
    await screen.findByRole("textbox", { name: "Repository" })
  ).toBeInTheDocument();
});

test("a marketplace opens on its own page, which links back to Marketplaces", async () => {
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
  expect(
    within(screen.getByLabelText("admin-page-title")).queryByRole("link")
  ).not.toBeInTheDocument();
  const back = screen.getByRole("link", { name: "Marketplaces" });
  expect(back).toHaveAttribute("href", "/app/customize/plugins?marketplaces=");
  await setupUser().click(back);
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
  expect(
    await screen.findByRole("button", { name: "Manage marketplaces" })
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

test("an Organization library plugin is From your organization, and each company marketplace has its own section after it, by name", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  const other = { id: "other", email: "other@example.com" };
  mockFetch({
    "/api/plugins": {
      builtins: [],
      customs: [
        plugin("lib", "library-kit", {
          owner: other,
          marketplace: ORGANIZATION_LIBRARY,
        }),
        plugin("zeta", "zeta-kit", {
          owner: null,
          marketplace: githubMarketplace({
            id: "m-zeta",
            name: "zeta-tools",
            repository: "zeta/tools",
          }),
        }),
        plugin("acme", "acme-kit", {
          owner: null,
          marketplace: githubMarketplace({
            id: "m-acme",
            name: "acme-tools",
            repository: "acme/tools",
          }),
        }),
      ],
    },
  });
  render(<CustomizePluginsPage />);

  const organization = await screen.findByRole("region", {
    name: catalogCopy.sections.organization,
  });
  expect(within(organization).getByText("library-kit")).toBeInTheDocument();
  const acme = screen.getByRole("region", { name: "acme-tools" });
  const zeta = screen.getByRole("region", { name: "zeta-tools" });
  expect(within(acme).getByText("acme-kit")).toBeInTheDocument();
  expect(within(acme).getByText("Marketplace · acme/tools")).toBeVisible();
  expect(within(zeta).getByText("zeta-kit")).toBeInTheDocument();
  expect(
    screen
      .getAllByRole("region")
      .map((region) => region.getAttribute("aria-label"))
  ).toEqual([catalogCopy.sections.organization, "acme-tools", "zeta-tools"]);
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

  await user.click(screen.getByRole("button", { name: "Manage marketplaces" }));

  expect(await screen.findByRole("link", { name: "Plugins" })).toHaveAttribute(
    "href",
    "/app/customize/plugins?q=finance"
  );
});

test("a built-in plugin is From Onyx and always on, and a one-skill built-in is left out", async () => {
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

  const builtIns = await screen.findByRole("region", {
    name: catalogCopy.sections.builtin,
  });
  expect(within(builtIns).getByText("deep-research")).toBeInTheDocument();
  expect(within(builtIns).getByText(catalogCopy.state.alwaysOn)).toBeVisible();
  expect(screen.queryByText("pptx")).not.toBeInTheDocument();
  expect(
    screen.queryByText(messages.customize.plugins.empty.title)
  ).not.toBeInTheDocument();
});

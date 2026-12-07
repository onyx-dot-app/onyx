import { PointerEventsCheckLevel } from "@testing-library/user-event";
import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { toast } from "@opal/layouts";
import { mockFetch, requestBody } from "@tests/setup/integrationTestUtils";
import CustomizePluginsPage from "@/sections/customize/CustomizePluginsPage";
import { customFixture } from "@/lib/skills/__fixtures__/picker";
import {
  MARKETPLACE_ID,
  detailFixture,
  summaryFixture,
} from "@/sections/marketplaces/__fixtures__/marketplace";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => window.location.pathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
}));
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({
    isGlobalHolder: true,
    isScopedManager: false,
  }),
}));
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({
    user: { id: "user-me", email: "me@example.com" },
    isAdmin: true,
  }),
}));

function plugin(id: string, name: string, over = {}) {
  return customFixture({
    id,
    name,
    kind: "plugin",
    owner: { id: "user-me", email: "me@example.com" },
    ...over,
  });
}

test("an admin's installed list leaves out the private plugins of other members", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins/installed");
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
  window.history.replaceState(null, "", "/app/customize/plugins/installed");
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

test("a plugin with a skill that does not load says which plugin keeps the name", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins/installed");
  mockFetch({
    "/api/plugins": {
      builtins: [],
      customs: [
        plugin("held", "own-kit", {
          name_in_use: {
            name: "own-kit:review",
            used_by_plugin: "own-kit",
            used_by_source: "Acme",
          },
        }),
      ],
    },
  });
  render(<CustomizePluginsPage />);

  expect(
    await screen.findByText(
      /Not loaded: own-kit:review is already used by own-kit \(Acme\)/
    )
  ).toBeInTheDocument();
});

test("a plugin that is not installed is a tile under Available that opens it", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  mockFetch({
    "/api/plugins": {
      builtins: [],
      customs: [plugin("kit", "my-kit", { enabled: false })],
    },
  });
  render(<CustomizePluginsPage />);

  await setupUser().click(
    await screen.findByRole("button", { name: "Open my-kit" })
  );

  expect(window.location.pathname).toBe("/app/customize/plugins/kit");
});

test("+ on a catalog plugin installs it and says so", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  const toastSuccess = jest.spyOn(toast, "success");
  const kit = plugin("kit", "my-kit", { enabled: false });
  const fetchMock = mockFetch({
    "/api/plugins": { builtins: [], customs: [kit] },
    "PUT /api/plugins/kit/enabled": { ...kit, enabled: true },
  });
  render(<CustomizePluginsPage />);

  await setupUser().click(
    await screen.findByRole("button", { name: "Install my-kit" })
  );

  expect(fetchMock).toHaveBeenCalledWith(
    "/api/plugins/kit/enabled",
    expect.objectContaining({ method: "PUT" })
  );
  await waitFor(() =>
    expect(toastSuccess).toHaveBeenCalledWith("Installed the my-kit plugin")
  );
});

test("the catalog keeps organization and shared plugins apart, in the order of the Skills tab", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  const other = { id: "other", email: "other@example.com" };
  mockFetch({
    "/api/plugins": {
      builtins: [],
      customs: [
        plugin("org", "org-kit", {
          enabled: false,
          owner: other,
          published_version_number: 1,
        }),
        plugin("shared", "shared-kit", {
          enabled: false,
          owner: other,
          published_version_number: null,
          is_personal: false,
        }),
        plugin("mine", "my-kit", { enabled: false }),
        plugin("synced", "synced-kit", {
          enabled: false,
          owner: null,
          marketplace: {
            id: "m1",
            name: "tools",
            kind: "github",
            repository: "acme/tools",
            personal: false,
          },
        }),
      ],
    },
  });
  render(<CustomizePluginsPage />);

  await screen.findByRole("button", { name: "Open org-kit" });
  expect(
    screen.getAllByRole("region").map((region) => region.ariaLabel)
  ).toEqual([
    "From your organization",
    "Shared with you",
    "Created by you",
    "tools (company)",
  ]);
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

test("Manage marketplaces opens the marketplaces page under a Plugins breadcrumb", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  mockFetch({
    "/api/plugins": { builtins: [], customs: [] },
    "/api/marketplaces": {
      marketplaces: [summaryFixture({ scope: "company" })],
    },
  });
  render(<CustomizePluginsPage />);

  // The page lists no marketplaces itself.
  expect(
    screen.queryByRole("table", { name: "Marketplaces" })
  ).not.toBeInTheDocument();
  const user = setupUser();
  await user.click(
    await screen.findByRole("button", { name: "Manage marketplaces" })
  );
  expect(window.location.search).toBe("?marketplaces=");
  expect(
    await screen.findByRole("link", { name: "Back to Plugins" })
  ).toBeInTheDocument();
  const table = await screen.findByRole("table", { name: "Marketplaces" });
  expect(within(table).getByText("acme/plugins (company)")).toBeVisible();

  await user.click(screen.getByRole("button", { name: "Add marketplace" }));
  expect(window.location.search).toBe("?marketplaces=new");
  expect(
    await screen.findByRole("textbox", { name: "Repository" })
  ).toBeInTheDocument();
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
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

test("a marketplace opens on its own page under a Marketplaces breadcrumb", async () => {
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
      name: `${detailFixture().name} (personal)`,
    })
  ).toBeInTheDocument();
  await setupUser().click(
    screen.getByRole("button", { name: "Back to Marketplaces" })
  );
  expect(window.location.search).toBe("?marketplaces=");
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
    screen.getByRole("button", { name: "Actions for acme/plugins" })
  );
  await user.click(await screen.findByRole("menuitem", { name: /Sync now/ }));
  await screen.findByText(/3 plugins/);
  // Every subscriber refreshes in the same effect pass, so the first refetch
  // means all of them ran.
  await waitFor(() => expect(skillFetches()).toBeGreaterThan(before));
  expect(skillFetches()).toBe(before + 1);
});

test("two copies of a plugin say which marketplace each comes from", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins/installed");
  const marketplace = {
    name: "anthropic-agent-skills",
    kind: "github" as const,
    repository: "anthropics/skills",
  };
  mockFetch({
    "/api/plugins": {
      builtins: [],
      customs: [
        plugin("company", "academy-guide", {
          owner: null,
          marketplace: { ...marketplace, id: "m-company", personal: false },
        }),
        plugin("personal", "academy-guide", {
          marketplace: { ...marketplace, id: "m-personal", personal: true },
        }),
      ],
    },
  });
  render(<CustomizePluginsPage />);

  expect(
    await screen.findByText(/^from anthropic-agent-skills \(company\)/)
  ).toBeInTheDocument();
  expect(
    screen.getByText(/^from anthropic-agent-skills \(personal\)/)
  ).toBeInTheDocument();
});

test("in the catalog, each marketplace is its own source and says whether it is personal", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  const marketplace = {
    name: "anthropic-agent-skills",
    kind: "github" as const,
    repository: "anthropics/skills",
  };
  mockFetch({
    "/api/plugins": {
      builtins: [],
      customs: [
        plugin("company", "academy-guide", {
          enabled: false,
          owner: null,
          marketplace: { ...marketplace, id: "m-company", personal: false },
        }),
        plugin("personal", "academy-guide", {
          enabled: false,
          marketplace: { ...marketplace, id: "m-personal", personal: true },
        }),
        plugin("company-copy", "academy-guide", {
          enabled: false,
          owner: null,
          marketplace: { ...marketplace, id: "m-copy", personal: false },
        }),
      ],
    },
  });
  render(<CustomizePluginsPage />);

  await screen.findAllByRole("button", { name: "Open academy-guide" });
  // Two company marketplaces of one name stay two sources.
  const regions = screen.getAllByRole("region");
  expect(regions.map((region) => region.ariaLabel)).toEqual([
    "anthropic-agent-skills (company)",
    "anthropic-agent-skills (company)",
    "anthropic-agent-skills (personal)",
  ]);
  for (const region of regions)
    expect(
      within(region).getAllByRole("button", { name: "Open academy-guide" })
    ).toHaveLength(1);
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
    // The marketplaces open in the drawer, as on the Customize tab.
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

  test("filters the plugins by group, as the skills table does", async () => {
    window.history.replaceState(null, "", "/admin/plugins");
    const summary = (group_id: number, group_name: string) => ({
      group_id,
      group_name,
      permission: null,
      installation_policy: "AVAILABLE",
    });
    mockFetch({
      "/api/plugins": {
        builtins: [],
        customs: [
          plugin("design", "design-kit", {
            group_summaries: [summary(3, "Design")],
          }),
          plugin("ops", "ops-kit", { group_summaries: [summary(4, "Ops")] }),
        ],
      },
      "/api/marketplaces": { marketplaces: [] },
    });
    render(<CustomizePluginsPage />);
    const user = setupUser();

    const filter = await screen.findByRole("combobox", {
      name: "Filter by group",
    });
    expect(filter).toHaveValue("All groups");
    await user.click(filter);
    await user.click(screen.getByRole("option", { name: "Ops" }));

    expect(
      screen.getByRole("row", { name: "Open ops-kit" })
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("row", { name: "Open design-kit" })
    ).not.toBeInTheDocument();
  });

  test("every plugin outside a marketplace is under one Organization library pill", async () => {
    window.history.replaceState(null, "", "/admin/plugins");
    mockFetch({
      "/api/plugins": {
        builtins: [],
        customs: [
          plugin("mine", "my-kit"),
          plugin("orphan", "orphan-kit", { owner: null }),
          plugin("pub", "pub-kit", { published_version_number: 1 }),
          plugin("synced", "synced-kit", {
            owner: null,
            marketplace: {
              id: "m-company",
              name: "acme/plugins",
              kind: "github",
              repository: "acme/plugins",
              personal: false,
            },
          }),
          plugin("own-synced", "own-synced-kit", {
            owner: null,
            marketplace: {
              id: "m-personal",
              name: "acme/plugins",
              kind: "github",
              repository: "acme/plugins",
              personal: true,
            },
          }),
        ],
      },
      "/api/marketplaces": { marketplaces: [] },
    });
    render(<CustomizePluginsPage />);
    const user = setupUser();

    await screen.findByRole("row", { name: "Open orphan-kit" });
    // The source shows only in the pills: All, the organization, then each
    // marketplace. No row repeats it.
    expect(
      screen.queryByRole("button", { name: "Created by you" })
    ).not.toBeInTheDocument();
    for (const text of ["No owner", "by you", "from your organization"]) {
      expect(screen.queryByText(text)).not.toBeInTheDocument();
    }

    await user.click(
      screen.getByRole("button", { name: "Organization library" })
    );
    for (const name of ["my-kit", "orphan-kit", "pub-kit"]) {
      expect(
        screen.getByRole("row", { name: `Open ${name}` })
      ).toBeInTheDocument();
    }
    expect(
      screen.queryByRole("row", { name: "Open synced-kit" })
    ).not.toBeInTheDocument();

    // A marketplace pill says whose it is: two can have one name.
    await user.click(
      screen.getByRole("button", { name: "acme/plugins (company)" })
    );
    expect(
      screen.getByRole("row", { name: "Open synced-kit" })
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("row", { name: "Open my-kit" })
    ).not.toBeInTheDocument();
    // A marketplace of the same name is its own source.
    expect(
      screen.queryByRole("row", { name: "Open own-synced-kit" })
    ).not.toBeInTheDocument();
    await user.click(
      screen.getByRole("button", { name: "acme/plugins (personal)" })
    );
    expect(
      screen.getByRole("row", { name: "Open own-synced-kit" })
    ).toBeInTheDocument();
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
    await user.click(
      await screen.findByRole("menuitem", { name: "Uninstall" })
    );

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Uninstall 2 plugins?")).toBeVisible();
    const list = within(dialog).getByRole("list");
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
    await user.click(within(dialog).getByRole("button", { name: "Uninstall" }));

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
    await user.click(
      await screen.findByRole("menuitem", { name: "Uninstall" })
    );
    await user.click(
      within(await screen.findByRole("dialog")).getByRole("button", {
        name: "Uninstall",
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

    expect(
      await screen.findByRole("checkbox", { name: "Select viewed-kit" })
    ).toHaveAttribute("aria-disabled", "true");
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

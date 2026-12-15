import { PointerEventsCheckLevel } from "@testing-library/user-event";
import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { mockFetch, requestBody } from "@tests/setup/integrationTestUtils";
import { ToastProvider, toast } from "@opal/layouts";
import { useMarketplaces } from "@/lib/marketplaces/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import MarketplacesTable from "@/sections/marketplaces/MarketplacesTable";
import {
  MARKETPLACE_ID,
  detailFixture,
  summaryFixture,
} from "@/sections/marketplaces/__fixtures__/marketplace";

let mockIsMobile = false;
let mockCanCreate = true;
let mockIsManager = true;
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: (permission: string) => ({
    isGlobalHolder:
      permission === jest.requireActual("@/lib/types").Permission.MANAGE_PLUGINS
        ? mockIsManager
        : mockCanCreate,
    isScopedManager: false,
  }),
}));
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ user: { id: "user-me", email: "me@example.com" } }),
}));
jest.mock("@/hooks/useScreenSize", () => ({
  __esModule: true,
  default: () => ({ isMobile: mockIsMobile }),
}));

const DETAIL_URL = `/api/marketplaces/${MARKETPLACE_ID}`;

function user() {
  return setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
}

afterEach(() => {
  jest.restoreAllMocks();
  mockIsMobile = false;
  mockCanCreate = true;
  mockIsManager = true;
});

interface TableProps {
  pluginCounts?: ReadonlyMap<string, number>;
  onViewPlugins?: (filter: string) => void;
}

/** The plugins that the Plugins table lists, by marketplace filter value. */
function counts(byFilter: Record<string, number>): Map<string, number> {
  return new Map(Object.entries(byFilter));
}

function Table(props: TableProps) {
  return (
    <MarketplacesTable list={useMarketplaces()} onOpen={jest.fn()} {...props} />
  );
}

test("lists each marketplace with its source, plugin count and sync", async () => {
  mockFetch({
    "/api/marketplaces": {
      marketplaces: [
        summaryFixture({ ref: "v2", folder: "catalog", scope: "company" }),
      ],
    },
  });
  render(<Table />);

  const table = await screen.findByRole("table", { name: "Marketplaces" });
  // A company marketplace shows only its name.
  expect(within(table).getByText("acme/plugins")).toBeVisible();
  expect(within(table).queryByText(/\(company\)/)).not.toBeInTheDocument();
  expect(
    within(table).getByText("acme/plugins/catalog@v2")
  ).toBeInTheDocument();
  expect(within(table).getByText("2 plugins")).toBeInTheDocument();
  expect(within(table).getByText("Synced")).toBeInTheDocument();
});

test("a marketplace named after its repository shows no source line", async () => {
  mockFetch({ "/api/marketplaces": { marketplaces: [summaryFixture()] } });
  render(<Table />);

  const table = await screen.findByRole("table", { name: "Marketplaces" });
  // The title says whose it is: two marketplaces can have one name.
  expect(within(table).getByText("acme/plugins (personal)")).toBeVisible();
  expect(within(table).queryByText("acme/plugins")).not.toBeInTheDocument();
});

test("the search matches the title the table shows", async () => {
  mockFetch({ "/api/marketplaces": { marketplaces: [summaryFixture()] } });
  render(<Table />);
  const table = await screen.findByRole("table", { name: "Marketplaces" });

  await user().type(
    screen.getByPlaceholderText("Search marketplaces"),
    "(personal)"
  );

  expect(within(table).getByText("acme/plugins (personal)")).toBeVisible();
});

test("each search term matches the name or the repository on its own", async () => {
  mockFetch({
    "/api/marketplaces": {
      marketplaces: [
        summaryFixture({
          id: "m-team",
          name: "Team Tools",
          repository: "acme/tools",
          scope: "company",
        }),
        summaryFixture({ id: "m-other", name: "Other", repository: "x/y" }),
      ],
    },
  });
  render(<Table />);
  const table = await screen.findByRole("table", { name: "Marketplaces" });

  await user().type(
    screen.getByPlaceholderText("Search marketplaces"),
    "tools acme"
  );

  expect(within(table).getByText("Team Tools")).toBeVisible();
  expect(within(table).queryByText(/^Other/)).not.toBeInTheDocument();
});

test("a failed sync shows its reason and offers Sync now", async () => {
  const error = "The GitHub connection of me@example.com is gone.";
  const fetchMock = mockFetch({
    "/api/marketplaces": {
      marketplaces: [summaryFixture({ last_error: error })],
    },
    [`POST ${DETAIL_URL}/sync`]: detailFixture({ syncing: true }),
  });
  render(<Table />);

  expect(
    await screen.findByText("The last sync of acme/plugins (personal) failed")
  ).toBeInTheDocument();
  // The attention card gives the reason; the Sync cell gives the time.
  expect(screen.getAllByText(error)).toHaveLength(1);
  expect(screen.getByText("Sync failed")).toBeInTheDocument();

  await user().click(screen.getByRole("button", { name: "Sync now" }));
  await waitFor(() =>
    expect(
      fetchMock.mock.calls.some(
        ([url, init]) => url === `${DETAIL_URL}/sync` && init?.method === "POST"
      )
    ).toBe(true)
  );
});

test("without create:plugins a failed sync offers no Sync now", async () => {
  mockCanCreate = false;
  mockFetch({
    "/api/marketplaces": {
      marketplaces: [summaryFixture({ last_error: "Gone." })],
    },
  });
  render(<Table />);
  const actor = user();

  expect(
    await screen.findByText("The last sync of acme/plugins (personal) failed")
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Sync now" })
  ).not.toBeInTheDocument();
  await actor.click(
    screen.getByRole("button", { name: "Actions for acme/plugins (personal)" })
  );
  // Replace login starts a sync too, so the server refuses both.
  expect(
    (await screen.findAllByRole("menuitem")).map((item) => item.textContent)
  ).toEqual(["View details", "Uninstall"]);
});

test("a running sync disables Sync now", async () => {
  mockFetch({
    "/api/marketplaces": { marketplaces: [summaryFixture({ syncing: true })] },
  });
  render(<Table />);
  const actor = user();

  expect(await screen.findByText("Syncing")).toBeInTheDocument();
  await actor.click(
    screen.getByRole("button", { name: "Actions for acme/plugins (personal)" })
  );
  expect(
    await screen.findByRole("menuitem", { name: /Sync now/ })
  ).toHaveAttribute("aria-disabled", "true");
});

test("a marketplace that never synced offers Sync now", async () => {
  mockFetch({
    "/api/marketplaces": {
      marketplaces: [
        summaryFixture({ last_synced_at: null, last_synced_revision: null }),
      ],
    },
  });
  render(<Table />);
  const actor = user();

  expect(await screen.findByText("Not synced")).toBeInTheDocument();
  await actor.click(
    screen.getByRole("button", { name: "Actions for acme/plugins (personal)" })
  );
  expect(
    await screen.findByRole("menuitem", { name: /Sync now/ })
  ).not.toHaveAttribute("aria-disabled", "true");
});

test("Uninstall names the plugins that it uninstalls before it asks to confirm", async () => {
  const fetchMock = mockFetch({
    "/api/marketplaces": { marketplaces: [summaryFixture()] },
    [DETAIL_URL]: detailFixture(),
    [`DELETE ${DETAIL_URL}`]: new Response("null"),
  });
  render(<Table />);

  await user().click(
    await screen.findByRole("button", {
      name: "Actions for acme/plugins (personal)",
    })
  );
  await user().click(
    await screen.findByRole("menuitem", { name: /Uninstall/ })
  );

  const list = await screen.findByRole("list", {
    name: "Plugins to uninstall",
  });
  expect(within(list).getByText("review-kit")).toBeInTheDocument();
  expect(within(list).getByText("plan-kit")).toBeInTheDocument();
  expect(within(list).queryByText("npm-kit")).not.toBeInTheDocument();

  await user().click(screen.getByRole("button", { name: "Uninstall" }));
  await waitFor(() =>
    expect(
      fetchMock.mock.calls.some(
        ([url, init]) => url === DETAIL_URL && init?.method === "DELETE"
      )
    ).toBe(true)
  );
});

test("Uninstall stays disabled when the plugin list does not load", async () => {
  mockFetch({
    "/api/marketplaces": { marketplaces: [summaryFixture()] },
    [DETAIL_URL]: new Response(JSON.stringify({ detail: "boom" }), {
      status: 500,
    }),
  });
  render(<Table />);

  await user().click(
    await screen.findByRole("button", {
      name: "Actions for acme/plugins (personal)",
    })
  );
  await user().click(
    await screen.findByRole("menuitem", { name: /Uninstall/ })
  );

  expect(
    await screen.findByText("Could not load the plugins of this marketplace.")
  ).toBeInTheDocument();
  expect(screen.queryByText("This marketplace has no plugins.")).toBeNull();
  expect(screen.getByRole("button", { name: "Uninstall" })).toBeDisabled();
});

test("the default access item shows only for a company marketplace", async () => {
  const fetchMock = mockFetch({
    "/api/marketplaces": {
      marketplaces: [summaryFixture({ scope: "company" })],
    },
    [`PUT ${DETAIL_URL}/default-access`]: detailFixture({
      scope: "company",
      default_installation_policy: "DEFAULT",
    }),
  });
  render(<Table />);
  const actor = user();

  // A company marketplace's menu names it without a scope.
  await actor.click(
    await screen.findByRole("button", { name: "Actions for acme/plugins" })
  );
  await actor.click(
    await screen.findByRole("menuitem", { name: /Default Access/ })
  );
  const dialog = await screen.findByRole("dialog");
  await actor.click(
    within(dialog).getByRole("combobox", { name: "Default Access" })
  );
  await actor.click(await screen.findByRole("option", { name: /^Installed/ }));
  await actor.click(within(dialog).getByRole("button", { name: "Save" }));

  await waitFor(() =>
    expect(
      requestBody(fetchMock, "PUT", `${DETAIL_URL}/default-access`)
    ).toEqual({ installation_policy: "DEFAULT" })
  );
});

test("a member sees a company marketplace with no actions", async () => {
  mockFetch({
    "/api/marketplaces": {
      marketplaces: [summaryFixture({ scope: "company", can_manage: false })],
    },
  });
  render(<Table />);

  await screen.findByRole("table", { name: "Marketplaces" });
  expect(
    screen.queryByRole("button", {
      name: "Actions for acme/plugins",
    })
  ).not.toBeInTheDocument();
});

test("a failed marketplace the user cannot manage shows its reason in the table", async () => {
  const error = "The GitHub connection of admin@example.com is gone.";
  mockFetch({
    "/api/marketplaces": {
      marketplaces: [
        summaryFixture({
          scope: "company",
          can_manage: false,
          last_error: error,
        }),
      ],
    },
  });
  render(<Table />);

  const table = await screen.findByRole("table", { name: "Marketplaces" });
  expect(within(table).getByText(error)).toBeInTheDocument();
  expect(
    screen.queryByText("The last sync of acme/plugins failed")
  ).not.toBeInTheDocument();
});

test("Replace login warns when the new login has no GitHub connection", async () => {
  mockFetch({
    "/api/marketplaces": { marketplaces: [summaryFixture()] },
    [`POST ${DETAIL_URL}/replace-login`]: detailFixture({
      login_has_github: false,
    }),
  });
  const warning = jest.spyOn(toast, "warning").mockReturnValue("toast-id");
  render(<Table />);
  const actor = user();

  await actor.click(
    await screen.findByRole("button", {
      name: "Actions for acme/plugins (personal)",
    })
  );
  await actor.click(
    await screen.findByRole("menuitem", { name: /Replace login/ })
  );
  await actor.click(
    within(await screen.findByRole("dialog")).getByRole("button", {
      name: "Replace login",
    })
  );
  await waitFor(() =>
    expect(warning).toHaveBeenCalledWith(
      expect.stringContaining("you have not connected GitHub")
    )
  );
});

test("Replace login names the login it replaces and waits for a confirm", async () => {
  const fetchMock = mockFetch({
    "/api/marketplaces": {
      marketplaces: [
        summaryFixture({
          login_user: { id: "user-admin", email: "admin@example.com" },
        }),
      ],
    },
    [`POST ${DETAIL_URL}/replace-login`]: detailFixture(),
  });
  render(<Table />);
  const actor = user();
  const replaced = () =>
    fetchMock.mock.calls.some(([url]) => url === `${DETAIL_URL}/replace-login`);
  const ask = async () => {
    await actor.click(
      await screen.findByRole("button", {
        name: "Actions for acme/plugins (personal)",
      })
    );
    await actor.click(
      await screen.findByRole("menuitem", { name: /Replace login/ })
    );
    return screen.findByRole("dialog");
  };

  const dialog = await ask();
  expect(dialog).toHaveAccessibleName(
    /^Replace the login of acme\/plugins \(personal\)\?/
  );
  expect(dialog).toHaveAccessibleDescription(
    /syncs this marketplace as admin@example\.com/
  );
  await actor.click(within(dialog).getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(replaced()).toBe(false);

  await actor.click(
    within(await ask()).getByRole("button", { name: "Replace login" })
  );
  await waitFor(() => expect(replaced()).toBe(true));
});

test("Replace login names no login when it is gone or is the user", async () => {
  mockFetch({
    "/api/marketplaces": {
      marketplaces: [
        summaryFixture({
          login_user: { id: "user-me", email: "me@example.com" },
        }),
      ],
    },
  });
  render(<Table />);
  const actor = user();

  await actor.click(
    await screen.findByRole("button", {
      name: "Actions for acme/plugins (personal)",
    })
  );
  await actor.click(
    await screen.findByRole("menuitem", { name: /Replace login/ })
  );
  expect(await screen.findByRole("dialog")).toHaveAccessibleDescription(
    /^If you continue, Onyx syncs this marketplace as you\./
  );
});

test("Sync now says that the marketplace is syncing, which holds when a sync already runs", async () => {
  mockFetch({
    "/api/marketplaces": { marketplaces: [summaryFixture()] },
    [`POST ${DETAIL_URL}/sync`]: detailFixture({ syncing: true }),
  });
  const success = jest.spyOn(toast, "success").mockReturnValue("toast-id");
  render(<Table />);
  const actor = user();

  await actor.click(
    await screen.findByRole("button", {
      name: "Actions for acme/plugins (personal)",
    })
  );
  await actor.click(await screen.findByRole("menuitem", { name: /Sync now/ }));

  await waitFor(() =>
    expect(success).toHaveBeenCalledWith("acme/plugins (personal) is syncing.")
  );
});

test("with the libraries, the table lists each source of plugins with its count and default access", async () => {
  mockFetch({
    "/api/marketplaces": {
      marketplaces: [
        summaryFixture({
          scope: "company",
          default_installation_policy: "REQUIRED",
        }),
      ],
    },
    [SWR_KEYS.organizationLibraryDefaultAccess]: {
      installation_policy: "DEFAULT",
    },
  });
  render(
    <Table pluginCounts={counts({ library: 4, upload: 1, builtin: 3 })} />
  );

  const table = await screen.findByRole("table", { name: "Marketplaces" });
  await within(table).findByText("Installed");
  const cells = (name: string) =>
    within(within(table).getByText(name).closest("tr") ?? table)
      .getAllByRole("cell")
      .map((cell) => cell.textContent);
  // The members' uploads are private, and Onyx's plugins are always on.
  expect(cells("Organization library").slice(1, 4)).toEqual([
    "4 plugins",
    "Installed",
    "Upload only",
  ]);
  expect(cells("Made by members").slice(1, 4)).toEqual([
    "1 plugin",
    "",
    "Upload only",
  ]);
  expect(cells("acme/plugins").slice(1, 4)).toEqual([
    "2 plugins",
    "Required",
    "Synced",
  ]);
  expect(cells("Onyx library").slice(1, 4)).toEqual([
    "3 plugins",
    "",
    "Managed by Onyx",
  ]);
  expect(
    within(table)
      .getAllByRole("row")
      .slice(1)
      .map((row) => within(row).getAllByRole("cell")[0]?.textContent)
  ).toEqual([
    expect.stringMatching(/^Organization library/),
    expect.stringMatching(/^Made by members/),
    expect.stringMatching(/^acme\/plugins/),
    expect.stringMatching(/^Onyx library/),
  ]);
});

test("View in Plugins opens the Plugins table on the plugins of one marketplace", async () => {
  mockFetch({
    "/api/marketplaces": {
      marketplaces: [summaryFixture({ scope: "company" })],
    },
    [SWR_KEYS.organizationLibraryDefaultAccess]: {
      installation_policy: "AVAILABLE",
    },
  });
  const onViewPlugins = jest.fn();
  render(
    <Table
      pluginCounts={counts({
        library: 4,
        builtin: 3,
        [`marketplace:${MARKETPLACE_ID}`]: 2,
      })}
      onViewPlugins={onViewPlugins}
    />
  );
  const actor = user();
  const view = async (name: string) => {
    await actor.click(
      await screen.findByRole("button", { name: `Actions for ${name}` })
    );
    await actor.click(
      await screen.findByRole("menuitem", { name: "View in Plugins" })
    );
  };

  await view("Organization library");
  await view("acme/plugins");
  await actor.click(
    screen.getByRole("row", { name: "View the plugins of Onyx library" })
  );
  expect(onViewPlugins.mock.calls).toEqual([
    ["library"],
    [`marketplace:${MARKETPLACE_ID}`],
    ["builtin"],
  ]);

  // A marketplace with no plugins has no row in the Plugins table's filter.
  expect(
    screen.queryByRole("button", { name: "Actions for Made by members" })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("row", { name: "View the plugins of Made by members" })
  ).not.toBeInTheDocument();
});

test("a GitHub marketplace whose plugins the Plugins table does not list has no View in Plugins", async () => {
  mockFetch({
    "/api/marketplaces": {
      marketplaces: [summaryFixture({ scope: "company", plugin_count: 2 })],
    },
    [SWR_KEYS.organizationLibraryDefaultAccess]: {
      installation_policy: "AVAILABLE",
    },
  });
  render(
    <Table pluginCounts={counts({ library: 1 })} onViewPlugins={jest.fn()} />
  );
  const actor = user();

  await actor.click(
    await screen.findByRole("button", { name: "Actions for acme/plugins" })
  );
  await screen.findByRole("menuitem", { name: "View details" });
  expect(
    screen.queryByRole("menuitem", { name: "View in Plugins" })
  ).not.toBeInTheDocument();
});

test("a plugin manager sets the default access of the Organization library, which takes no Required", async () => {
  const fetchMock = mockFetch({
    "/api/marketplaces": { marketplaces: [] },
    [SWR_KEYS.organizationLibraryDefaultAccess]: {
      installation_policy: "AVAILABLE",
    },
    [`PUT ${SWR_KEYS.organizationLibraryDefaultAccess}`]: {
      installation_policy: "NOT_AVAILABLE",
    },
  });
  render(<Table pluginCounts={counts({})} />);
  const actor = user();

  await actor.click(
    await screen.findByRole("button", {
      name: "Actions for Organization library",
    })
  );
  await actor.click(
    await screen.findByRole("menuitem", { name: /Default Access/ })
  );
  const dialog = await screen.findByRole("dialog");
  await actor.click(
    within(dialog).getByRole("combobox", { name: "Default Access" })
  );
  expect(await screen.findAllByRole("option")).toHaveLength(3);
  expect(
    screen.queryByRole("option", { name: /^Required/ })
  ).not.toBeInTheDocument();
  await actor.click(screen.getByRole("option", { name: /^Not available/ }));
  await actor.click(within(dialog).getByRole("button", { name: "Save" }));

  await waitFor(() =>
    expect(
      requestBody(fetchMock, "PUT", SWR_KEYS.organizationLibraryDefaultAccess)
    ).toEqual({
      installation_policy: "NOT_AVAILABLE",
    })
  );
});

test("a default access that does not load shows an error with a retry", async () => {
  let failing = true;
  mockFetch({
    "/api/marketplaces": { marketplaces: [] },
    [SWR_KEYS.organizationLibraryDefaultAccess]: () =>
      failing
        ? new Response(JSON.stringify({ detail: "Down." }), { status: 500 })
        : { installation_policy: "NOT_AVAILABLE" },
  });
  render(
    <ToastProvider>
      <Table pluginCounts={counts({ library: 1 })} />
    </ToastProvider>
  );

  expect(
    await screen.findByText("Could not load Default Access.")
  ).toBeVisible();
  failing = false;
  await user().click(screen.getByRole("button", { name: "Try again" }));

  expect(await screen.findByText("Not available")).toBeVisible();
  await waitFor(() =>
    expect(
      screen.queryByText("Could not load Default Access.")
    ).not.toBeInTheDocument()
  );
});

test("a user who can add plugins but is no organization-wide plugin manager does not read or set the library default", async () => {
  mockIsManager = false;
  const fetchMock = mockFetch({
    "/api/marketplaces": { marketplaces: [summaryFixture()] },
  });
  render(<Table pluginCounts={counts({ library: 2, builtin: 1 })} />);

  await screen.findByText("Organization library");
  expect(
    screen.queryByRole("button", { name: "Actions for Organization library" })
  ).not.toBeInTheDocument();
  // The permission to add plugins still gives Replace login.
  await user().click(
    screen.getByRole("button", { name: "Actions for acme/plugins (personal)" })
  );
  expect(
    await screen.findByRole("menuitem", { name: /Replace login/ })
  ).toBeVisible();
  expect(
    fetchMock.mock.calls.some(
      ([url]) => url === SWR_KEYS.organizationLibraryDefaultAccess
    )
  ).toBe(false);
});

test("a failed marketplace the user cannot manage shows its reason at phone width", async () => {
  mockIsMobile = true;
  const error = "The GitHub connection of admin@example.com is gone.";
  mockFetch({
    "/api/marketplaces": {
      marketplaces: [
        summaryFixture({
          scope: "company",
          can_manage: false,
          last_error: error,
        }),
      ],
    },
  });
  render(<Table />);

  const table = await screen.findByRole("table", { name: "Marketplaces" });
  expect(within(table).getByText(error)).toBeInTheDocument();
});

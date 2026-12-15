import { PointerEventsCheckLevel } from "@testing-library/user-event";
import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { mockFetch, requestBody } from "@tests/setup/integrationTestUtils";
import { toast } from "@opal/layouts";
import { useMarketplaces } from "@/lib/marketplaces/hooks";
import MarketplacesTable from "@/sections/marketplaces/MarketplacesTable";
import {
  MARKETPLACE_ID,
  detailFixture,
  summaryFixture,
} from "@/sections/marketplaces/__fixtures__/marketplace";

let mockIsMobile = false;
let mockCanCreate = true;
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({
    isGlobalHolder: mockCanCreate,
    isScopedManager: false,
  }),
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
});

function Table() {
  return <MarketplacesTable list={useMarketplaces()} onOpen={jest.fn()} />;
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
  expect(
    await screen.findByRole("menuitem", { name: /Replace login/ })
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("menuitem", { name: /Sync now/ })
  ).not.toBeInTheDocument();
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
  await waitFor(() =>
    expect(warning).toHaveBeenCalledWith(
      expect.stringContaining("you have not connected GitHub")
    )
  );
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

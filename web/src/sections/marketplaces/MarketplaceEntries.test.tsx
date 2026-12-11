import { render, screen, setupUser } from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import { customFixture } from "@/lib/skills/__fixtures__/picker";
import messages from "@/i18n/messages/en.json";
import type {
  MarketplaceDetail,
  MarketplaceEntry,
} from "@/lib/marketplaces/types";
import MarketplaceEntries from "@/sections/marketplaces/MarketplaceEntries";

function entry(
  key: string,
  reason: string | null,
  pluginId: string | null = null
): MarketplaceEntry {
  return {
    key,
    path: `plugins/${key}`,
    status: reason ? "blocked" : "ok",
    reason,
    reason_code: null,
    unused_parts: [],
    plugin_id: pluginId,
  };
}

beforeEach(() => {
  window.history.replaceState(null, "", "/app/customize/plugins");
});
afterEach(() => jest.restoreAllMocks());

test("an entry with a reason is found by its path", async () => {
  mockFetch({ "/api/plugins": { builtins: [], customs: [] } });
  const marketplace = {
    entries: [entry("lint", "Needs hooks"), entry("docs", null)],
    plugins: [],
  } as unknown as MarketplaceDetail;
  render(
    <MarketplaceEntries marketplace={marketplace} onOpenPlugin={jest.fn()} />
  );

  await setupUser().type(
    screen.getByRole("searchbox", { name: "Search entries" }),
    "plugins/lint"
  );

  expect(screen.getByText("lint")).toBeInTheDocument();
  expect(screen.queryByText("docs")).not.toBeInTheDocument();
});

test("a status that a sync clears shows every entry again", async () => {
  mockFetch({ "/api/plugins": { builtins: [], customs: [] } });
  const user = setupUser();
  const before = {
    entries: [entry("lint", "Needs hooks"), entry("docs", null)],
    plugins: [],
  } as unknown as MarketplaceDetail;
  const { rerender } = render(
    <MarketplaceEntries marketplace={before} onOpenPlugin={jest.fn()} />
  );
  await user.click(screen.getByRole("button", { name: "Filter by status" }));
  await user.click(
    await screen.findByRole("option", { name: /Cannot install/ })
  );
  expect(screen.queryByText("docs")).not.toBeInTheDocument();

  const after = {
    entries: [entry("lint", null), entry("docs", null)],
    plugins: [],
  } as unknown as MarketplaceDetail;
  rerender(<MarketplaceEntries marketplace={after} onOpenPlugin={jest.fn()} />);

  expect(screen.getByText("docs")).toBeInTheDocument();
});

test("only a plugin from the user's plugin list opens; another says it is not available", async () => {
  mockFetch({
    "/api/plugins": {
      builtins: [],
      customs: [customFixture({ id: "p-open", name: "lint", kind: "plugin" })],
    },
  });
  const onOpenPlugin = jest.fn();
  const marketplace = {
    entries: [entry("lint", null, "p-open"), entry("docs", null, "p-hidden")],
    plugins: [],
  } as unknown as MarketplaceDetail;
  render(
    <MarketplaceEntries marketplace={marketplace} onOpenPlugin={onOpenPlugin} />
  );

  expect(
    await screen.findByText(messages.plugins.marketplaces.entries.notAvailable)
  ).toBeInTheDocument();
  const user = setupUser();
  await user.click(screen.getByText("docs"));
  expect(onOpenPlugin).not.toHaveBeenCalled();
  await user.click(screen.getByText("lint"));
  expect(onOpenPlugin).toHaveBeenCalledWith("p-open");
});

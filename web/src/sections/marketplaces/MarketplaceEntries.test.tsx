import { render, screen, setupUser } from "@tests/setup/test-utils";
import type {
  MarketplaceDetail,
  MarketplaceEntry,
} from "@/lib/marketplaces/types";
import MarketplaceEntries from "@/sections/marketplaces/MarketplaceEntries";

function entry(key: string, reason: string | null): MarketplaceEntry {
  return {
    key,
    path: `plugins/${key}`,
    status: reason ? "blocked" : "ok",
    reason,
    reason_code: null,
    unused_parts: [],
    plugin_id: null,
  };
}

test("an entry with a reason is found by its path", async () => {
  const marketplace = {
    entries: [entry("lint", "Needs hooks"), entry("docs", null)],
    plugins: [],
  } as unknown as MarketplaceDetail;
  render(<MarketplaceEntries marketplace={marketplace} />);

  await setupUser().type(
    screen.getByRole("searchbox", { name: "Search entries" }),
    "plugins/lint"
  );

  expect(screen.getByText("lint")).toBeInTheDocument();
  expect(screen.queryByText("docs")).not.toBeInTheDocument();
});

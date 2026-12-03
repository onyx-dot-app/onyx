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

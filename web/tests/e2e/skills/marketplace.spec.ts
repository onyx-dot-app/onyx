import { expect, test } from "@tests/e2e/fixtures/base";
import { MarketplacesPage } from "@tests/e2e/pages/MarketplacesPage";
import { FakeMarketplacesApi } from "@tests/e2e/utils/marketplaces";

test.describe("GitHub marketplaces", () => {
  test("add a marketplace from a repository, then sync it", async ({
    page,
  }) => {
    const api = await FakeMarketplacesApi.install(page);
    const marketplaces = new MarketplacesPage(page);

    await marketplaces.openAddForm();
    await marketplaces.enterSource({
      repository: "acme/plugins",
      folder: "catalog",
      ref: "main",
    });
    await marketplaces.expectResolved([
      "acme/plugins",
      "catalog",
      "main",
      "review-kit",
      "Will install",
      "remote-kit",
      "Checked during sync",
      "acme-plugins: 2 plugins to add",
    ]);
    await marketplaces.expectEntryDetails("remote-kit", [
      "From acme/remote-kit",
    ]);
    await marketplaces.filterByStatus("Cannot use (1)");
    await marketplaces.expectResolved([
      "npm-kit",
      "Not yet supported",
      "Onyx cannot install a plugin from a 'npm' source.",
    ]);
    await marketplaces.add();

    await marketplaces.expectDetail([
      "acme/plugins",
      "catalog",
      "main",
      "Personal",
      "Synced",
    ]);

    await marketplaces.syncNow();
    await expect.poll(() => api.syncRequests.length).toBe(1);
    await marketplaces.expectDetail(["Synced"]);
  });
});

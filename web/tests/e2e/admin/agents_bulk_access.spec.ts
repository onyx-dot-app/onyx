import { test, expect } from "@tests/e2e/fixtures/base";
import { AdminAgentsPage } from "@tests/e2e/pages/AdminAgentsPage";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";

test.use({ storageState: "admin_auth.json" });

test("Admin → Agents sets availability on the selected agents only, from the bulk menu @exclusive", async ({
  page,
}) => {
  const api = new OnyxApiClient(page.request);
  const stamp = Date.now();
  const first = `Bulk menu agent A ${stamp}`;
  const second = `Bulk menu agent B ${stamp}`;
  const unselected = `Bulk menu agent C ${stamp}`;
  const ids: number[] = [];
  try {
    const selected = [
      await api.createAgent(first),
      await api.createAgent(second),
    ];
    const unselectedId = await api.createAgent(unselected);
    ids.push(...selected, unselectedId);

    const agents = new AdminAgentsPage(page);
    await agents.goto();
    await agents.search(String(stamp));
    await agents.select(first);
    await agents.select(second);
    await agents.expectSelectedCount(2);
    await agents.setBulkAvailabilityFromMenu("On by default");

    for (const id of selected)
      expect((await api.getAssistant(id)).installation_policy).toBe("DEFAULT");
    expect((await api.getAssistant(unselectedId)).installation_policy).toBe(
      "AVAILABLE"
    );
  } finally {
    for (const id of ids) await api.deleteAgent(id);
  }
});

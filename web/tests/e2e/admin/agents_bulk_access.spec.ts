import { test, expect } from "@tests/e2e/fixtures/base";
import { AdminAgentsPage } from "@tests/e2e/pages/AdminAgentsPage";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";

test.use({ storageState: "admin_auth.json" });

test("Admin → Agents sets Required on the selected agents only @exclusive", async ({
  page,
}) => {
  const api = new OnyxApiClient(page.request);
  const stamp = Date.now();
  const first = `Bulk agent A ${stamp}`;
  const second = `Bulk agent B ${stamp}`;
  const unselected = `Bulk agent C ${stamp}`;
  const ids: number[] = [];
  try {
    const firstId = await api.createAgent(first);
    ids.push(firstId);
    const secondId = await api.createAgent(second);
    ids.push(secondId);
    const unselectedId = await api.createAgent(unselected);
    ids.push(unselectedId);

    const agents = new AdminAgentsPage(page);
    await agents.goto();
    await agents.search(String(stamp));
    for (const name of [first, second, unselected])
      await expect(agents.row(name)).toBeVisible();

    await agents.select(first);
    await agents.select(second);
    await agents.expectSelectedCount(2);
    await agents.openBulkSharing();
    await agents.applyBulkAvailability("Required", 2);

    for (const id of [firstId, secondId])
      expect((await api.getAssistant(id)).installation_policy).toBe("REQUIRED");
    expect((await api.getAssistant(unselectedId)).installation_policy).toBe(
      "AVAILABLE"
    );
  } finally {
    for (const id of ids) await api.deleteAgent(id);
  }
});

test("Admin → Agents sets availability from the bulk menu @exclusive", async ({
  page,
}) => {
  const api = new OnyxApiClient(page.request);
  const stamp = Date.now();
  const first = `Bulk menu agent A ${stamp}`;
  const second = `Bulk menu agent B ${stamp}`;
  const ids: number[] = [];
  try {
    ids.push(await api.createAgent(first));
    ids.push(await api.createAgent(second));

    const agents = new AdminAgentsPage(page);
    await agents.goto();
    await agents.search(String(stamp));
    await agents.select(first);
    await agents.select(second);
    await agents.expectSelectedCount(2);
    await agents.setBulkAvailabilityFromMenu("On by default");

    for (const id of ids)
      expect((await api.getAssistant(id)).installation_policy).toBe("DEFAULT");
  } finally {
    for (const id of ids) await api.deleteAgent(id);
  }
});

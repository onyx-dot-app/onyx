import { chatWithSavedAgent } from "@tests/e2e/utils/agentUtils";
import { AgentEditorPage } from "@tests/e2e/pages/AgentEditorPage";
import { test } from "@tests/e2e/fixtures/base";
import { loginAsRandomUser } from "@tests/e2e/utils/auth";
import {
  grantAddAgents,
  deleteGrantGroups,
} from "@tests/e2e/utils/grantPermissions";
import {
  sendMessage,
  startNewChat,
  verifyAgentIsChosen,
  verifyDefaultAgentIsChosen,
} from "@tests/e2e/utils/chatActions";
import { CustomizePage } from "@tests/e2e/pages/CustomizePage";
import { AppShellPage } from "@tests/e2e/pages/AppShellPage";

test.describe("Live Agent Tests", () => {
  const grantGroupIds: number[] = [];

  test.afterAll(async ({ browser }) => {
    await deleteGrantGroups(browser, grantGroupIds);
    grantGroupIds.length = 0;
  });

  test("Chat workflow", async ({ page, browser }) => {
    await page.context().clearCookies();
    const { email } = await loginAsRandomUser(page);
    grantGroupIds.push(await grantAddAgents(browser, email));

    await page.goto("/app");
    await page.waitForLoadState("networkidle");

    await sendMessage(page, "Hi");

    await startNewChat(page);

    await verifyDefaultAgentIsChosen(page);

    await new AppShellPage(page).openAgents();
    await new CustomizePage(page).newAgentButton.click();
    await page.locator('input[name="name"]').click();
    await page.locator('input[name="name"]').fill("Test Assistant");
    await page.locator('textarea[name="description"]').click();
    await page
      .locator('textarea[name="description"]')
      .fill("Test Assistant Description");
    await new AgentEditorPage(page).instructionsInput.click();
    await new AgentEditorPage(page).instructionsInput.fill(
      "Test Assistant Instructions"
    );
    await page.getByRole("button", { name: "Create" }).click();
    await chatWithSavedAgent(page);

    await verifyAgentIsChosen(page, "Test Assistant");

    await startNewChat(page);
    await page.waitForLoadState("networkidle");

    await verifyDefaultAgentIsChosen(page);
  });
});

import { test, expect } from "@tests/e2e/fixtures/base";
import { loginAsRandomUser } from "@tests/e2e/utils/auth";
import { AgentEditorPage } from "@tests/e2e/pages/AgentEditorPage";
import {
  grantAddAgents,
  deleteGrantGroups,
} from "@tests/e2e/utils/grantPermissions";

/**
 * E2E test to verify user files are properly attached to assistants.
 *
 * This test prevents a regression where user_file_ids were not being saved
 * with an assistant, causing uploaded files to not be associated with the
 * persona in the database. Create sets the name and instructions; the
 * Knowledge tab of the agent's page attaches the files.
 */

test.describe("User File Attachment to Assistant", () => {
  const grantGroupIds: number[] = [];

  test.afterAll(async ({ browser }) => {
    await deleteGrantGroups(browser, grantGroupIds);
    grantGroupIds.length = 0;
  });

  // Run serially to avoid session conflicts between parallel workers
  test.describe.configure({ mode: "serial" });

  test("should persist user file attachment after creating assistant", async ({
    page,
    browser,
  }) => {
    await page.context().clearCookies();
    const { email } = await loginAsRandomUser(page);
    // POST /api/persona is 403 without it.
    grantGroupIds.push(await grantAddAgents(browser, email));

    const agentName = `User File Test ${Date.now()}`;
    const agentDescription = "Testing user file persistence";
    const assistantInstructions = "Help users with their uploaded files.";
    const testFileName = `test-file-${Date.now()}.txt`;
    const testFileContent =
      "This is test content for the user file attachment test.";

    const editor = new AgentEditorPage(page);
    await editor.goto();
    await editor.fill({
      name: agentName,
      description: agentDescription,
      instructions: assistantInstructions,
    });
    const agentId = await editor.create();
    await editor.editTab(agentId, "Knowledge");

    await expect(editor.knowledgeToggle).toHaveAttribute(
      "aria-checked",
      "false"
    );
    await editor.enableKnowledge();

    await editor.openFiles();
    // The upload also attaches the file. A click on its row would detach it.
    await editor.uploadFile(testFileName, testFileContent);
    await expect(editor.fileText(testFileName)).toBeVisible();
    await editor.save();

    console.log(
      `[test] Saved the files of assistant ${agentName} (ID ${agentId}), now verifying file persistence...`
    );

    await editor.editTab(agentId, "Knowledge");
    await expect(editor.knowledgeToggle).toHaveAttribute(
      "aria-checked",
      "true"
    );

    await editor.openFiles();
    const fileNameWithoutExt = testFileName.replace(".txt", "");
    await expect(editor.fileText(fileNameWithoutExt)).toBeVisible();
    await expect(editor.selectedFileRow(fileNameWithoutExt)).toBeVisible();

    console.log(
      `[test] Successfully verified user file ${testFileName} is persisted and selected for assistant ${agentName}`
    );
  });

  test("should persist multiple user files after editing assistant", async ({
    page,
    browser,
  }) => {
    await page.context().clearCookies();
    const { email } = await loginAsRandomUser(page);
    // POST /api/persona is 403 without it.
    grantGroupIds.push(await grantAddAgents(browser, email));

    const agentName = `Multi-File Test ${Date.now()}`;
    const testFileName1 = `test-file-1-${Date.now()}.txt`;
    const testFileName2 = `test-file-2-${Date.now()}.txt`;
    const testFileContent = "Test content for multi-file test.";

    const editor = new AgentEditorPage(page);
    await editor.goto();
    await editor.fill({
      name: agentName,
      description: "Testing multiple user files",
      instructions: "Help with multiple files.",
    });
    const agentId = await editor.create();
    await editor.editTab(agentId, "Knowledge");
    await editor.enableKnowledge();

    await editor.openFiles();
    // Each upload also attaches its file. A click on a row would detach it.
    await editor.uploadFile(testFileName1, testFileContent);
    await editor.uploadFile(testFileName2, testFileContent);
    await editor.save();

    await editor.editTab(agentId, "Knowledge");
    await editor.openFiles();
    for (const fileName of [testFileName1, testFileName2]) {
      const fileNameWithoutExt = fileName.replace(".txt", "");
      await expect(editor.fileText(fileNameWithoutExt)).toBeVisible();
      await expect(editor.selectedFileRow(fileNameWithoutExt)).toBeVisible();
    }

    console.log(
      `[test] Successfully verified multiple user files are persisted for assistant ${agentName}`
    );
  });
});

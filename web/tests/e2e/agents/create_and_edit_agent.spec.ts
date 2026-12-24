import { test, expect, Browser } from "@tests/e2e/fixtures/base";
import { loginAs, loginAsWorkerUser } from "@tests/e2e/utils/auth";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
import { AgentEditorPage } from "@tests/e2e/pages/AgentEditorPage";
import { expectElementScreenshot } from "@tests/e2e/utils/visualRegression";
import { Permission } from "@/lib/types";
import {
  grantWorkerPermissions,
  cleanupPermissionGroup,
} from "@tests/e2e/utils/permissions";

test.describe("Assistant Creation and Edit Verification", () => {
  test.describe.configure({ mode: "serial" });

  test.describe("User Files Only", () => {
    let userFilesAssistantId: number | null = null;
    let permGroupId: number | undefined;

    test.afterAll(async ({ browser }: { browser: Browser }) => {
      if (userFilesAssistantId !== null) {
        const context = await browser.newContext({
          storageState: "admin_auth.json",
        });
        const page = await context.newPage();
        const cleanupClient = new OnyxApiClient(page.request);
        await cleanupClient.deleteAgent(userFilesAssistantId);
        await context.close();
        console.log(
          "[test] Cleanup completed - deleted User Files Only assistant"
        );
      }
      await cleanupPermissionGroup(browser, permGroupId);
    });

    test("should create assistant with user files when no connectors exist @exclusive", async ({
      page,
    }, testInfo) => {
      permGroupId = await grantWorkerPermissions(page, testInfo.workerIndex, [
        Permission.ADD_AGENTS,
      ]);

      await page.context().clearCookies();
      await loginAsWorkerUser(page, testInfo.workerIndex);

      const agentName = "E2E User Files Assistant";
      const agentDescription = "Testing user file uploads without connectors";
      const assistantInstructions = "Help users with their documents.";

      const editor = new AgentEditorPage(page);
      await editor.goto();
      await editor.fill({
        name: agentName,
        description: agentDescription,
        instructions: assistantInstructions,
      });
      userFilesAssistantId = await editor.create();

      // Without connectors, the Knowledge tab offers the user's files.
      await editor.editTab(userFilesAssistantId, "Knowledge");
      await expect(editor.knowledgeToggle).toHaveAttribute(
        "aria-checked",
        "false"
      );
      await editor.enableKnowledge();

      await editor.openFiles();
      await expect(editor.addFileButton).toBeVisible();

      console.log(
        `[test] Successfully created assistant without connectors: ${agentName}`
      );
    });
  });

  test.describe("With Knowledge", () => {
    let ccPairId: number;
    let documentSetId: number;
    let knowledgeAssistantId: number | null = null;
    let permGroupId: number | undefined;

    test.afterAll(async ({ browser }: { browser: Browser }) => {
      // Cleanup using browser fixture (worker-scoped) to avoid per-test fixture limitation
      const context = await browser.newContext({
        storageState: "admin_auth.json",
      });
      const page = await context.newPage();
      const cleanupClient = new OnyxApiClient(page.request);

      if (knowledgeAssistantId !== null) {
        await cleanupClient.deleteAgent(knowledgeAssistantId);
      }
      if (ccPairId && documentSetId) {
        await cleanupClient.deleteDocumentSet(documentSetId);
        await cleanupClient.deleteCCPair(ccPairId);
      }

      await context.close();
      console.log(
        "[test] Cleanup completed - deleted assistant, connector, and document set"
      );
      await cleanupPermissionGroup(browser, permGroupId);
    });

    test("should create and edit assistant with Knowledge enabled", async ({
      page,
    }, testInfo) => {
      permGroupId = await grantWorkerPermissions(page, testInfo.workerIndex, [
        Permission.ADD_AGENTS,
        Permission.MANAGE_DOCUMENT_SETS,
      ]);

      // Login as admin to create connector and document set (requires admin permissions)
      await page.context().clearCookies();
      await loginAs(page, "admin");

      const onyxApiClient = new OnyxApiClient(page.request);
      ccPairId = await onyxApiClient.createFileConnector("Test Connector");
      documentSetId = await onyxApiClient.createDocumentSet(
        "Test Document Set",
        [ccPairId]
      );

      await page.context().clearCookies();
      await loginAsWorkerUser(page, testInfo.workerIndex);

      const agentName = "Test Assistant 1";
      const agentDescription = "This is a test assistant description.";
      const assistantInstructions = "These are the test instructions.";
      const assistantReminder = "Initial reminder.";
      const assistantStarterMessage = "Initial starter message?";

      const editedAssistantName = "Edited Assistant";
      const editedAssistantDescription = "This is the edited description.";
      const editedAssistantInstructions = "These are the edited instructions.";
      const editedAssistantReminder = "Edited reminder.";
      const editedAssistantStarterMessage = "Edited starter message?";

      // Create sets the name, description and instructions; each tab of
      // the agent's page sets the rest and saves on its own.
      const editor = new AgentEditorPage(page);
      await editor.goto();
      await editor.fill({
        name: agentName,
        description: agentDescription,
        instructions: assistantInstructions,
      });
      knowledgeAssistantId = await editor.create();
      const agentId = knowledgeAssistantId;

      await expect(editor.mainContainer).toBeVisible();
      await expectElementScreenshot(editor.mainContainer, {
        name: "welcome-page-with-assistant-main",
        hide: ["[data-testid='model-selector']"],
      });

      // One edit mode changes four tabs, and one Save sends them together.
      await editor.editTab(agentId, "Overview");
      await editor.starterMessageInput().fill(assistantStarterMessage);

      await editor.showTab("Instructions");
      await editor.remindersInput.fill(assistantReminder);

      await editor.showTab("Knowledge");
      await expect(editor.knowledgeToggle).not.toBeDisabled();
      await editor.enableKnowledge();
      await editor.openDocumentSets();
      await editor.selectDocumentSet(documentSetId);

      await editor.showTab("Settings");
      await editor.setKnowledgeCutoffToday();
      // A tab change keeps the other tabs' changes.
      await editor.showTab("Overview");
      await expect(editor.starterMessageInput()).toHaveValue(
        assistantStarterMessage
      );
      const saves: string[] = [];
      page.on("request", (request) => {
        if (
          request.method() === "PATCH" &&
          /\/api\/persona\/\d+\/fields$/.test(new URL(request.url()).pathname)
        )
          saves.push(request.url());
      });
      await editor.save();
      expect(saves).toHaveLength(1);

      const createdAgent = await onyxApiClient.getAssistant(agentId);
      expect(
        createdAgent.tools.some((t) => t.in_code_tool_id === "SearchTool"),
        "Agent with knowledge enabled should have SearchTool in tools"
      ).toBe(true);
      expect(createdAgent.task_prompt).toBe(assistantReminder);
      expect(createdAgent.search_start_date).not.toBeNull();

      // Edit mode opens with the saved values.
      await editor.editTab(agentId, "Overview");
      await expect(editor.descriptionInput).toHaveValue(agentDescription);
      await expect(editor.starterMessageInput()).toHaveValue(
        assistantStarterMessage
      );
      await editor.descriptionInput.fill(editedAssistantDescription);
      await editor.starterMessageInput().fill(editedAssistantStarterMessage);
      await editor.save();

      await editor.editTab(agentId, "Instructions");
      await expect(editor.instructionsInput).toHaveValue(assistantInstructions);
      await expect(editor.remindersInput).toHaveValue(assistantReminder);
      await editor.instructionsInput.fill(editedAssistantInstructions);
      await editor.remindersInput.fill(editedAssistantReminder);
      await editor.save();

      await editor.rename(editedAssistantName);

      // A save of other tabs keeps the knowledge and SearchTool.
      const editedAgent = await onyxApiClient.getAssistant(agentId);
      expect(editedAgent.name).toBe(editedAssistantName);
      expect(editedAgent.description).toBe(editedAssistantDescription);
      expect(editedAgent.system_prompt).toBe(editedAssistantInstructions);
      expect(editedAgent.task_prompt).toBe(editedAssistantReminder);
      expect(
        editedAgent.tools.some((t) => t.in_code_tool_id === "SearchTool"),
        "Agent should still have SearchTool after edits of other tabs"
      ).toBe(true);
      expect(editedAgent.search_start_date).not.toBeNull();

      await editor.editTab(agentId, "Knowledge");
      await expect(editor.knowledgeToggle).toHaveAttribute(
        "aria-checked",
        "true"
      );
      await editor.openDocumentSets();
      const documentSetRowAfterEdit = editor.documentSetRow(documentSetId);
      await expect(documentSetRowAfterEdit).toBeVisible();
      await expect(documentSetRowAfterEdit).toHaveAttribute(
        "data-selected",
        "true"
      );

      console.log(
        `[test] Successfully tested Knowledge-enabled assistant: ${agentName}`
      );
    });
  });
});

import { test, expect, Page, Browser } from "@tests/e2e/fixtures/base";
import { loginAs, loginAsWorkerUser } from "@tests/e2e/utils/auth";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
import { AgentEditorPage } from "@tests/e2e/pages/AgentEditorPage";
import { expectElementScreenshot } from "@tests/e2e/utils/visualRegression";
import { Permission } from "@/lib/types";
import {
  grantWorkerPermissions,
  cleanupPermissionGroup,
} from "@tests/e2e/utils/permissions";

const getNameInput = (page: Page) => page.locator('input[name="name"]');
const getDescriptionInput = (page: Page) =>
  page.locator('textarea[name="description"]');
const getInstructionsTextarea = (page: Page) =>
  page.locator('textarea[name="instructions"]');
const getReminderTextarea = (page: Page) =>
  page.locator('textarea[name="reminders"]');
const getKnowledgeToggle = (page: Page) =>
  page.locator('button[role="switch"][name="enable_knowledge"]');

// Helper function to set date using the Opal InputDatePicker (sets today).
// The picker is a segmented MM/DD/YYYY field — type the segments and commit
// with Enter; there is no "Select Date" button or Today action.
const setKnowledgeCutoffDate = async (page: Page) => {
  const dateGroup = page
    .locator('label:has-text("Knowledge Cutoff Date")')
    .locator("..")
    .locator('[role="group"][aria-label="Date"]');

  const today = new Date();
  await dateGroup.getByLabel("Month").fill(String(today.getMonth() + 1));
  await dateGroup.getByLabel("Day").fill(String(today.getDate()));
  await dateGroup.getByLabel("Year").fill(String(today.getFullYear()));
  await dateGroup.getByLabel("Year").press("Enter");

  // The commit is async React state; the zero-padded values are the signal
  // that it landed rather than reverting the draft.
  await expect(dateGroup.getByLabel("Month")).toHaveValue(
    String(today.getMonth() + 1).padStart(2, "0")
  );
  await expect(dateGroup.getByLabel("Day")).toHaveValue(
    String(today.getDate()).padStart(2, "0")
  );
  await expect(dateGroup.getByLabel("Year")).toHaveValue(
    String(today.getFullYear())
  );
};
const getStarterMessageInput = (page: Page, index: number = 0) =>
  page.locator(`input[name="starter_messages.${index}"]`);

const navigateToDocumentSetsView = async (page: Page) => {
  // First, check if we need to click "View / Edit" or "Add" button to open the knowledge panel
  const viewEditButton = page.getByLabel("knowledge-view-edit");
  const addButton = page.getByLabel("knowledge-add-button");

  if (await viewEditButton.isVisible()) {
    await viewEditButton.click();
  } else if (await addButton.isVisible()) {
    await addButton.click();
  }

  const documentSetsButton = page.getByLabel("knowledge-add-document-sets");
  if (await documentSetsButton.isVisible()) {
    await documentSetsButton.click();
  } else {
    const sidebarDocumentSets = page.getByLabel(
      "knowledge-sidebar-document-sets"
    );
    if (await sidebarDocumentSets.isVisible()) {
      await sidebarDocumentSets.click();
    }
  }

  await page.waitForTimeout(500);
};

const selectDocumentSet = async (page: Page, documentSetId: number) => {
  const documentSetRow = page.getByLabel(`document-set-row-${documentSetId}`);
  await expect(documentSetRow).toBeVisible({ timeout: 5000 });
  await documentSetRow.click();
};

const navigateToFilesView = async (page: Page) => {
  // First, check if we need to click "View / Edit" or "Add" button to open the knowledge panel
  const viewEditButton = page.getByLabel("knowledge-view-edit");
  const addButton = page.getByLabel("knowledge-add-button");

  if (await viewEditButton.isVisible()) {
    await viewEditButton.click();
  } else if (await addButton.isVisible()) {
    await addButton.click();
  }

  const filesButton = page.getByLabel("knowledge-add-files");
  if (await filesButton.isVisible()) {
    await filesButton.click();
  } else {
    const sidebarFiles = page.getByLabel("knowledge-sidebar-files");
    if (await sidebarFiles.isVisible()) {
      await sidebarFiles.click();
    }
  }

  await page.waitForTimeout(500);
};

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
      await getNameInput(page).fill(agentName);
      await getDescriptionInput(page).fill(agentDescription);
      await getInstructionsTextarea(page).fill(assistantInstructions);
      userFilesAssistantId = await editor.create();

      // Without connectors, the Knowledge tab offers the user's files.
      await editor.editTab(userFilesAssistantId, "Knowledge");
      const knowledgeToggle = getKnowledgeToggle(page);
      await knowledgeToggle.scrollIntoViewIfNeeded();
      await expect(knowledgeToggle).toHaveAttribute("aria-checked", "false");
      await knowledgeToggle.click();

      await navigateToFilesView(page);

      const addFileButton = page.getByRole("button", {
        name: /add file/i,
      });
      await expect(addFileButton).toBeVisible();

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

      // Navigate to a page to ensure session is fully established
      await page.goto("/app");
      await page.waitForLoadState("networkidle");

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
      await getNameInput(page).fill(agentName);
      await getDescriptionInput(page).fill(agentDescription);
      await getInstructionsTextarea(page).fill(assistantInstructions);
      knowledgeAssistantId = await editor.create();
      const agentId = knowledgeAssistantId;

      const mainContainer = page.locator("[data-main-container]");
      await expect(mainContainer).toBeVisible();
      await expectElementScreenshot(mainContainer, {
        name: "welcome-page-with-assistant-main",
        hide: ["[data-testid='model-selector']"],
      });

      // One edit mode changes four tabs, and one Save sends them together.
      await editor.editTab(agentId, "Overview");
      await getStarterMessageInput(page).fill(assistantStarterMessage);

      await editor.showTab("Instructions");
      await getReminderTextarea(page).fill(assistantReminder);

      await editor.showTab("Knowledge");
      const knowledgeToggle = getKnowledgeToggle(page);
      await knowledgeToggle.scrollIntoViewIfNeeded();
      await expect(knowledgeToggle).not.toBeDisabled();
      await knowledgeToggle.click();
      await navigateToDocumentSetsView(page);
      await selectDocumentSet(page, documentSetId);

      await editor.showTab("Settings");
      await setKnowledgeCutoffDate(page);
      // A tab change keeps the other tabs' changes.
      await editor.showTab("Overview");
      await expect(getStarterMessageInput(page)).toHaveValue(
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
      await expect(getDescriptionInput(page)).toHaveValue(agentDescription);
      await expect(getStarterMessageInput(page)).toHaveValue(
        assistantStarterMessage
      );
      await getDescriptionInput(page).fill(editedAssistantDescription);
      await getStarterMessageInput(page).fill(editedAssistantStarterMessage);
      await editor.save();

      await editor.editTab(agentId, "Instructions");
      await expect(getInstructionsTextarea(page)).toHaveValue(
        assistantInstructions
      );
      await expect(getReminderTextarea(page)).toHaveValue(assistantReminder);
      await getInstructionsTextarea(page).fill(editedAssistantInstructions);
      await getReminderTextarea(page).fill(editedAssistantReminder);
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
      await expect(getKnowledgeToggle(page)).toHaveAttribute(
        "aria-checked",
        "true"
      );
      await navigateToDocumentSetsView(page);
      const documentSetRowAfterEdit = page.getByLabel(
        `document-set-row-${documentSetId}`
      );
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

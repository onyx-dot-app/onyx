import { AgentEditorPage } from "@tests/e2e/pages/AgentEditorPage";
import { test, expect, Page, Browser } from "@tests/e2e/fixtures/base";
import { loginAs, loginAsWorkerUser } from "@tests/e2e/utils/auth";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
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
  new AgentEditorPage(page).instructionsInput;
const getReminderTextarea = (page: Page) =>
  new AgentEditorPage(page).remindersInput;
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
const getCreateSubmitButton = (page: Page) =>
  page.locator('button[type="submit"]:has-text("Create")');
const getUpdateSubmitButton = (page: Page) =>
  page.locator('button[type="submit"]:has-text("Save")');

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

      await page.goto("/app/agents/create");

      await getNameInput(page).fill(agentName);
      await getDescriptionInput(page).fill(agentDescription);
      await getInstructionsTextarea(page).fill(assistantInstructions);

      const knowledgeToggle = getKnowledgeToggle(page);
      await knowledgeToggle.scrollIntoViewIfNeeded();
      await expect(knowledgeToggle).toHaveAttribute("aria-checked", "false");
      await knowledgeToggle.click();

      await navigateToFilesView(page);

      const addFileButton = page.getByRole("button", {
        name: /add file/i,
      });
      await expect(addFileButton).toBeVisible();

      await getCreateSubmitButton(page).click();

      await page.waitForURL(/.*\/app\?agentId=\d+.*/);
      const url = page.url();
      const agentIdMatch = url.match(/agentId=(\d+)/);
      expect(agentIdMatch).toBeTruthy();

      if (agentIdMatch) {
        userFilesAssistantId = Number(agentIdMatch[1]);
      }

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

      await page.goto("/app/agents/create");

      await getNameInput(page).fill(agentName);
      await getDescriptionInput(page).fill(agentDescription);
      await getInstructionsTextarea(page).fill(assistantInstructions);

      await getReminderTextarea(page).fill(assistantReminder);

      await setKnowledgeCutoffDate(page);

      const knowledgeToggle = getKnowledgeToggle(page);
      await knowledgeToggle.scrollIntoViewIfNeeded();

      await expect(knowledgeToggle).not.toBeDisabled();
      await knowledgeToggle.click();

      await navigateToDocumentSetsView(page);
      await selectDocumentSet(page, documentSetId);

      await getStarterMessageInput(page).fill(assistantStarterMessage);

      await getCreateSubmitButton(page).click();

      await page.waitForURL(/.*\/app\?agentId=\d+.*/);
      const url = page.url();
      const agentIdMatch = url.match(/agentId=(\d+)/);
      expect(agentIdMatch).toBeTruthy();
      const agentId = agentIdMatch ? agentIdMatch[1] : null;
      expect(agentId).not.toBeNull();
      knowledgeAssistantId = Number(agentId);

      const mainContainer = page.locator("[data-main-container]");
      await expect(mainContainer).toBeVisible();
      await expectElementScreenshot(mainContainer, {
        name: "welcome-page-with-assistant-main",
        hide: ["[data-testid='model-selector']"],
      });

      // Split the previous full-page screenshot into two scoped element
      // screenshots. The full-page variant was flaky because the sidebar can
      // pick up agents/projects/recents created by other tests; scoping to the
      // Agents section and the main container isolates the relevant UI.
      //
      // Locate the Agents SidebarSection by its title rather than a dedicated
      // test id: SidebarSection roots are the only elements carrying
      // `data-hover-group="sidebar-section"`, and we filter to the one whose
      // section title is exactly "Agents".
      // An agent's welcome page is in the Agents window, so its sidebar
      // already shows this section with the current agent.
      const agentsSidebarSection = page
        .locator('[data-hover-group="sidebar-section"]')
        .filter({ has: page.getByText("Agents", { exact: true }) });
      await expect(agentsSidebarSection).toBeVisible();
      await expectElementScreenshot(agentsSidebarSection, {
        name: "welcome-page-with-assistant-agents-sidebar",
      });

      const createdAgent =
        await onyxApiClient.getAssistant(knowledgeAssistantId);
      expect(
        createdAgent.tools.some((t) => t.in_code_tool_id === "SearchTool"),
        "Agent created with knowledge enabled should have SearchTool in tools"
      ).toBe(true);

      await page.goto(`/app/agents/edit/${agentId}`);
      await page.waitForURL(`**/app/agents/edit/${agentId}`);

      await expect(getNameInput(page)).toHaveValue(agentName);
      await expect(getDescriptionInput(page)).toHaveValue(agentDescription);
      await expect(getInstructionsTextarea(page)).toHaveText(
        assistantInstructions
      );

      await expect(getReminderTextarea(page)).toHaveText(assistantReminder);
      // Knowledge toggle should be enabled since we have a connector
      await expect(getKnowledgeToggle(page)).toHaveAttribute(
        "aria-checked",
        "true"
      );
      await navigateToDocumentSetsView(page);
      const documentSetRow = page.getByLabel(
        `document-set-row-${documentSetId}`
      );
      await expect(documentSetRow).toBeVisible();
      await expect(documentSetRow).toHaveAttribute("data-selected", "true");

      await expect(getStarterMessageInput(page)).toHaveValue(
        assistantStarterMessage
      );

      await getNameInput(page).fill(editedAssistantName);
      await getDescriptionInput(page).fill(editedAssistantDescription);
      await getInstructionsTextarea(page).fill(editedAssistantInstructions);
      await getReminderTextarea(page).fill(editedAssistantReminder);
      await setKnowledgeCutoffDate(page);
      await getStarterMessageInput(page).fill(editedAssistantStarterMessage);

      await getUpdateSubmitButton(page).click();

      await page.waitForURL(/.*\/app\?agentId=\d+.*/);
      expect(page.url()).toContain(`agentId=${agentId}`);

      // Verify SearchTool persists after editing (knowledge still enabled)
      const editedAgent = await onyxApiClient.getAssistant(
        knowledgeAssistantId!
      );
      expect(
        editedAgent.tools.some((t) => t.in_code_tool_id === "SearchTool"),
        "Agent should still have SearchTool after edit with knowledge enabled"
      ).toBe(true);

      await page.goto(`/app/agents/edit/${agentId}`);
      await page.waitForURL(`**/app/agents/edit/${agentId}`);

      await expect(getNameInput(page)).toHaveValue(editedAssistantName);
      await expect(getDescriptionInput(page)).toHaveValue(
        editedAssistantDescription
      );
      await expect(getInstructionsTextarea(page)).toHaveText(
        editedAssistantInstructions
      );

      await expect(getReminderTextarea(page)).toHaveText(
        editedAssistantReminder
      );
      await expect(getKnowledgeToggle(page)).toHaveAttribute(
        "aria-checked",
        "true"
      );
      // Verify document set is still selected after edit
      await navigateToDocumentSetsView(page);
      const documentSetRowAfterEdit = page.getByLabel(
        `document-set-row-${documentSetId}`
      );
      await expect(documentSetRowAfterEdit).toBeVisible();
      await expect(documentSetRowAfterEdit).toHaveAttribute(
        "data-selected",
        "true"
      );

      await expect(getStarterMessageInput(page)).toHaveValue(
        editedAssistantStarterMessage
      );

      console.log(
        `[test] Successfully tested Knowledge-enabled assistant: ${agentName}`
      );
    });
  });
});

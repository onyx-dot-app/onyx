import { test, expect, Page } from "@tests/e2e/fixtures/base";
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
 * when creating an assistant, causing uploaded files to not be associated
 * with the persona in the database.
 */

const getNameInput = (page: Page) => page.locator('input[name="name"]');
const getDescriptionInput = (page: Page) =>
  page.locator('textarea[name="description"]');
const getInstructionsTextarea = (page: Page) =>
  page.locator('textarea[name="instructions"]');
const getKnowledgeToggle = (page: Page) =>
  page.locator('button[role="switch"][name="enable_knowledge"]');
const getCreateSubmitButton = (page: Page) =>
  page.locator('button[type="submit"]:has-text("Create")');

const extractAssistantIdFromCreateResponse = (
  payload: Record<string, unknown> | null
): number | null => {
  if (!payload) {
    return null;
  }
  const rawId = payload.id ?? payload.assistant_id ?? payload.persona_id;
  if (typeof rawId === "number" && Number.isFinite(rawId)) {
    return rawId;
  }
  if (typeof rawId === "string") {
    const parsed = Number(rawId);
    if (Number.isFinite(parsed)) {
      return parsed;
    }
  }
  return null;
};

const createAgentAndGetId = async (page: Page): Promise<number> => {
  const createResponsePromise = page.waitForResponse(
    (response) => {
      if (response.request().method() !== "POST" || !response.ok()) {
        return false;
      }
      try {
        const pathname = new URL(response.url()).pathname;
        return /^\/api\/persona\/?$/.test(pathname);
      } catch {
        return false;
      }
    },
    { timeout: 30000 }
  );

  await getCreateSubmitButton(page).click();

  const createResponse = await createResponsePromise;

  await page.waitForURL(
    (url) => {
      const href = typeof url === "string" ? url : url.toString();
      return /\/app\?agentId=\d+/.test(href) || /\/app\?chatId=/.test(href);
    },
    { timeout: 20000 }
  );

  const agentIdFromUrl = page.url().match(/agentId=(\d+)/);
  if (agentIdFromUrl?.[1]) {
    return Number(agentIdFromUrl[1]);
  }

  const createPayload = (await createResponse
    .json()
    .catch(() => null)) as Record<string, unknown> | null;
  const agentIdFromResponse =
    extractAssistantIdFromCreateResponse(createPayload);
  if (agentIdFromResponse !== null) {
    return agentIdFromResponse;
  }

  throw new Error(
    `Assistant ID missing from URL (${page.url()}) and create response payload`
  );
};

const navigateToFilesView = async (page: Page) => {
  // Check if we need to click "View / Edit" or "Add" button to open the knowledge panel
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

async function uploadTestFile(
  page: Page,
  fileName: string,
  content: string,
  maxRetries: number = 3
): Promise<string> {
  const buffer = Buffer.from(content, "utf-8");

  for (let attempt = 1; attempt <= maxRetries; attempt++) {
    try {
      console.log(`[test] Upload attempt ${attempt} for ${fileName}`);

      const addFileButton = page.getByRole("button", { name: /add file/i });
      await expect(addFileButton).toBeVisible({ timeout: 5000 });
      await expect(addFileButton).toBeEnabled({ timeout: 5000 });

      // Set up file chooser listener before clicking
      const fileChooserPromise = page.waitForEvent("filechooser", {
        timeout: 5000,
      });
      await addFileButton.click();
      const fileChooser = await fileChooserPromise;

      // Wait for upload API completion to avoid racing the UI refresh.
      const uploadResponsePromise = page.waitForResponse(
        (response) =>
          response.url().includes("/api/user/projects/file/upload") &&
          response.request().method() === "POST",
        { timeout: 15000 }
      );

      await fileChooser.setFiles({
        name: fileName,
        mimeType: "text/plain",
        buffer: buffer,
      });
      const uploadResponse = await uploadResponsePromise;
      expect(uploadResponse.ok()).toBeTruthy();

      // Wait for network to settle after upload
      await page.waitForLoadState("networkidle", { timeout: 10000 });

      await page.waitForTimeout(500);

      const fileRow = page
        .locator('[aria-label^="user-file-row-"]')
        .filter({ hasText: fileName })
        .first();
      await expect(fileRow).toBeVisible({ timeout: 10000 });

      console.log(`[test] Successfully uploaded ${fileName}`);

      return fileName;
    } catch (error) {
      console.log(
        `[test] Upload attempt ${attempt} failed: ${
          error instanceof Error ? error.message : "unknown error"
        }`
      );
      if (attempt === maxRetries) {
        throw error;
      }
      await page.waitForTimeout(1000);
    }
  }

  throw new Error(
    `Failed to upload file ${fileName} after ${maxRetries} attempts`
  );
}

async function selectFileByName(page: Page, fileName: string): Promise<void> {
  const fileNameWithoutExt = fileName.replace(".txt", "");

  // Try to find and click the row containing the file name
  // First try by aria-label
  let fileRow = page.locator(`[aria-label^="user-file-row-"]`, {
    has: page.locator(`text=${fileNameWithoutExt}`),
  });

  if ((await fileRow.count()) === 0) {
    fileRow = page.locator("[data-selected]", {
      has: page.locator(`text=${fileNameWithoutExt}`),
    });
  }

  if ((await fileRow.count()) === 0) {
    fileRow = page
      .locator("div", {
        has: page.locator(`text=${fileNameWithoutExt}`),
      })
      .filter({
        has: page.locator('[role="checkbox"], input[type="checkbox"]'),
      })
      .first();
  }

  if ((await fileRow.count()) > 0) {
    await fileRow.click();
  } else {
    await page.locator(`text=${fileNameWithoutExt}`).first().click();
  }

  await page.waitForTimeout(300);
  console.log(`[test] Selected file: ${fileName}`);
}

test.describe("User File Attachment to Assistant", () => {
  const grantGroupIds: number[] = [];

  test.afterAll(async ({ browser }) => {
    await deleteGrantGroups(browser, grantGroupIds);
    grantGroupIds.length = 0;
  });

  // Run serially to avoid session conflicts between parallel workers
  test.describe.configure({ mode: "serial", retries: 1 });

  test("should persist user file attachment after creating assistant", async ({
    page,
    browser,
  }) => {
    await page.context().clearCookies();
    const { email } = await loginAsRandomUser(page);
    // POST /api/persona is 403 without it, and waitForResponse only matches ok()
    grantGroupIds.push(await grantAddAgents(browser, email));

    const agentName = `User File Test ${Date.now()}`;
    const agentDescription = "Testing user file persistence";
    const assistantInstructions = "Help users with their uploaded files.";
    const testFileName = `test-file-${Date.now()}.txt`;
    const testFileContent =
      "This is test content for the user file attachment test.";

    await new AgentEditorPage(page).goto();
    await page.waitForLoadState("networkidle");

    await getNameInput(page).fill(agentName);
    await getDescriptionInput(page).fill(agentDescription);
    await getInstructionsTextarea(page).fill(assistantInstructions);

    const knowledgeToggle = getKnowledgeToggle(page);
    await knowledgeToggle.scrollIntoViewIfNeeded();
    await expect(knowledgeToggle).toHaveAttribute("aria-checked", "false");
    await knowledgeToggle.click();
    await expect(knowledgeToggle).toHaveAttribute("aria-checked", "true");

    await navigateToFilesView(page);

    await uploadTestFile(page, testFileName, testFileContent);

    // NOTE: We do NOT call selectFileByName here because uploadTestFile
    // already adds the file to user_file_ids. Clicking again would toggle it OFF.

    // Verify file appears in the UI (use first() since file may appear in multiple places)
    const fileText = page.getByText(testFileName).first();
    await expect(fileText).toBeVisible();

    const agentId = await createAgentAndGetId(page);

    console.log(
      `[test] Created assistant ${agentName} with ID ${agentId}, now verifying file persistence...`
    );

    await new AgentEditorPage(page).gotoEdit(agentId);
    await page.waitForURL(`**/app/customize/agents/${agentId}/edit`);
    await page.waitForLoadState("networkidle");

    await expect(getKnowledgeToggle(page)).toHaveAttribute(
      "aria-checked",
      "true"
    );

    await navigateToFilesView(page);

    await page.waitForTimeout(1000);

    const fileNameWithoutExt = testFileName.replace(".txt", "");
    const fileTextAfterEdit = page
      .locator(`text=${fileNameWithoutExt}`)
      .first();
    await expect(fileTextAfterEdit).toBeVisible({ timeout: 10000 });

    await page.waitForTimeout(500);

    const fileRowAfterEdit = page.locator("[data-selected='true']", {
      has: page.locator(`text=${fileNameWithoutExt}`),
    });

    await expect(fileRowAfterEdit).toBeVisible({ timeout: 5000 });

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
    // POST /api/persona is 403 without it, and waitForResponse only matches ok()
    grantGroupIds.push(await grantAddAgents(browser, email));

    const agentName = `Multi-File Test ${Date.now()}`;
    const testFileName1 = `test-file-1-${Date.now()}.txt`;
    const testFileName2 = `test-file-2-${Date.now()}.txt`;
    const testFileContent = "Test content for multi-file test.";

    await new AgentEditorPage(page).goto();
    await page.waitForLoadState("networkidle");

    await getNameInput(page).fill(agentName);
    await getDescriptionInput(page).fill("Testing multiple user files");
    await getInstructionsTextarea(page).fill("Help with multiple files.");

    const knowledgeToggle = getKnowledgeToggle(page);
    await knowledgeToggle.scrollIntoViewIfNeeded();
    await knowledgeToggle.click();

    await navigateToFilesView(page);

    // Upload first file - automatically adds to user_file_ids
    await uploadTestFile(page, testFileName1, testFileContent);

    await uploadTestFile(page, testFileName2, testFileContent);

    // NOTE: We do NOT call selectFileByName because uploadTestFile
    // already adds files to user_file_ids. Clicking would toggle them OFF.

    const agentId = await createAgentAndGetId(page);

    await new AgentEditorPage(page).gotoEdit(agentId);
    await page.waitForLoadState("networkidle");

    await navigateToFilesView(page);

    await page.waitForTimeout(1000);

    for (const fileName of [testFileName1, testFileName2]) {
      const fileNameWithoutExt = fileName.replace(".txt", "");
      const fileText = page.locator(`text=${fileNameWithoutExt}`).first();
      await expect(fileText).toBeVisible({ timeout: 10000 });

      const fileRow = page.locator("[data-selected='true']", {
        has: page.locator(`text=${fileNameWithoutExt}`),
      });
      await expect(fileRow).toBeVisible({ timeout: 5000 });
    }

    console.log(
      `[test] Successfully verified multiple user files are persisted for assistant ${agentName}`
    );
  });
});

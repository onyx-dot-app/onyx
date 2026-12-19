import { expect, test } from "@tests/e2e/fixtures/base";
import { LibraryPage } from "@tests/e2e/pages/LibraryPage";
import {
  createLibraryFolder,
  deleteLibraryFolder,
  getMyFilesRootId,
  uploadLibraryTextFile,
} from "@tests/e2e/utils/library";

// Works in the admin user's Library, which other specs share, so it runs alone.
test.describe("Library file tabs", () => {
  let createdFolderId: string | null = null;

  test.afterEach(async ({ page }) => {
    try {
      if (createdFolderId) {
        await deleteLibraryFolder(page.request, createdFolderId);
      }
    } finally {
      createdFolderId = null;
    }
  });

  test("@exclusive opened files get tabs that switch, close and persist", async ({
    page,
  }) => {
    const library = new LibraryPage(page);
    const stamp = Date.now();
    const planName = `tabs-plan-${stamp}.txt`;
    const notesName = `tabs-notes-${stamp}.txt`;

    const rootId = await getMyFilesRootId(page.request);
    const folderId = await createLibraryFolder(
      page.request,
      rootId,
      `E2E tabs ${stamp}`
    );
    createdFolderId = folderId;
    const planId = await uploadLibraryTextFile(
      page.request,
      folderId,
      planName
    );
    const notesId = await uploadLibraryTextFile(
      page.request,
      folderId,
      notesName
    );

    await library.gotoFolder(folderId);
    await library.clearFileTabs();
    await library.gotoFolder(folderId);
    await expect(library.fileTabs.getByRole("tab")).toHaveCount(1);

    await library.openFile(planName, planId);
    // The Library tab returns to the folder it last showed.
    await library.fileTab("Library").click();
    await expect(library.breadcrumb).toBeVisible();
    await library.openFile(notesName, notesId);

    const tabs = library.fileTabs.getByRole("tab");
    await expect(tabs).toHaveText(["Library", planName, notesName]);
    await expect(library.fileTab(notesName)).toHaveAttribute(
      "aria-selected",
      "true"
    );

    await library.fileTab(planName).click();
    await page.waitForURL((url) => url.pathname === library.filePath(planId));
    await expect(library.fileHeader).toContainText(planName);

    // Closing the active tab opens its right neighbor.
    await library.closeFileTab(planName);
    await page.waitForURL((url) => url.pathname === library.filePath(notesId));
    await expect(tabs).toHaveText(["Library", notesName]);

    await page.reload();
    await expect(library.fileHeader).toContainText(notesName);
    await expect(tabs).toHaveText(["Library", notesName]);
    await expect(library.fileTab(notesName)).toHaveAttribute(
      "aria-selected",
      "true"
    );
  });
});

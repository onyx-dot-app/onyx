import { expect, test } from "@tests/e2e/fixtures/base";
import { AppShellPage } from "@tests/e2e/pages/AppShellPage";
import { LibraryPage } from "@tests/e2e/pages/LibraryPage";
import {
  createLibraryFolder,
  deleteLibraryFolder,
  getMyFilesRootId,
  uploadLibraryTextFile,
} from "@tests/e2e/utils/library";

// Works in the admin user's Library, which other specs share, so it runs alone.
test.describe("Library home", () => {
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

  test("@exclusive the rail opens the home, which searches and opens a file", async ({
    page,
  }) => {
    const shell = new AppShellPage(page);
    const library = new LibraryPage(page);
    const stamp = Date.now();
    const folderName = `E2E home ${stamp}`;
    const planName = `home-plan-${stamp}.txt`;
    const notesName = `home-notes-${stamp}.txt`;

    const rootId = await getMyFilesRootId(page.request);
    const folderId = await createLibraryFolder(
      page.request,
      rootId,
      folderName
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

    // The file page is the Library window's last page; the rail still
    // opens the home.
    await library.gotoFile(planId, planName);
    await shell.goto("/app");
    await library.waitForHome(() => shell.clickRailTab("library"));

    await expect(library.suggested).toBeVisible();
    await expect(library.suggestedCards.first()).toBeVisible();
    await expect(library.homeSearch).toBeVisible();
    await expect(library.row(planName)).toBeVisible();
    await expect(library.row(notesName)).toBeVisible();
    await expect(library.listRow(planName)).toContainText(folderName);
    await expect(library.listRow(planName)).toContainText("by you");
    await expect(library.sidebarTab(folderName)).toBeVisible();

    await expect(library.recentHeading).toHaveText("Recent");

    // Search looks at names; a miss offers a content search in a new chat.
    const missing = `apollo-${stamp}`;
    await library.searchHome(missing);
    await expect(library.askOnyxSearchLink).toHaveAttribute(
      "href",
      new RegExp(`user-prompt=.*${missing}`)
    );

    await library.searchHome(notesName);
    await expect(library.suggested).toBeHidden();
    await expect(library.row(notesName)).toBeVisible();
    await expect(library.row(planName)).toHaveCount(0);

    await library.row(notesName).click();
    await page.waitForURL(
      (url) => url.pathname === `/app/library/files/${notesId}`
    );
    await library.expectOpenFile(notesName);
  });

  test("@exclusive the title, search and New stay in one row across home, My files and a folder", async ({
    page,
  }) => {
    const library = new LibraryPage(page);
    const rootId = await getMyFilesRootId(page.request);
    const folderId = await createLibraryFolder(
      page.request,
      rootId,
      `E2E layout ${Date.now()}`
    );
    createdFolderId = folderId;

    await library.gotoView("all");
    const home = await library.headerTops();
    await library.expectHeaderInOneRow();
    await library.gotoMyFiles();
    expect(await library.headerTops()).toEqual(home);
    // A folder's path takes the place of the title.
    await library.gotoFolder(folderId);
    expect(await library.headerTops()).toEqual(home);
  });
});

import { expect, test } from "@tests/e2e/fixtures/base";
import { LibraryPage } from "@tests/e2e/pages/LibraryPage";
import {
  createLibraryFolder,
  deleteLibraryFolder,
  getMyFilesRootId,
  uploadLibraryTextFile,
} from "@tests/e2e/utils/library";

const VIEWPORTS = [
  { label: "1280", width: 1280, height: 800 },
  { label: "390", width: 390, height: 844 },
];

// Works in the admin user's Library, which other specs share, so it runs alone.
test.describe("Library row menu", () => {
  let folderId: string | null = null;

  test.afterEach(async ({ page }) => {
    if (folderId) {
      await deleteLibraryFolder(page.request, folderId);
      folderId = null;
    }
  });

  test("@exclusive a row's Ask Onyx button starts a chat about the file", async ({
    page,
  }) => {
    const library = new LibraryPage(page);
    const stamp = Date.now();
    const rootId = await getMyFilesRootId(page.request);
    folderId = await createLibraryFolder(
      page.request,
      rootId,
      `E2E ask ${stamp}`
    );
    const name = `ask-${stamp}.txt`;
    const fileId = await uploadLibraryTextFile(
      page.request,
      folderId,
      name,
      "hello\n"
    );

    await library.gotoFolder(folderId);
    await library.listRow(name).hover();
    await library.askOnyxButton(name).click();
    await page.waitForURL(
      (url) =>
        url.pathname === "/app" && url.searchParams.get("artifactId") === fileId
    );
  });

  for (const viewport of VIEWPORTS) {
    test(`@exclusive a file row menu shows Delete with no inner scroll at ${viewport.label} px`, async ({
      page,
    }) => {
      await page.setViewportSize({
        width: viewport.width,
        height: viewport.height,
      });
      const library = new LibraryPage(page);
      const stamp = Date.now();
      const rootId = await getMyFilesRootId(page.request);
      folderId = await createLibraryFolder(
        page.request,
        rootId,
        `E2E row menu ${viewport.label} ${stamp}`
      );
      const name = `row-menu-${viewport.label}-${stamp}.txt`;
      await uploadLibraryTextFile(page.request, folderId, name, "hello\n");

      await library.gotoFolder(folderId);
      await expect(library.row(name)).toBeVisible();

      const menu = await library.openRowMenu(name);
      // The last item: with no inner scroll, every item above it shows too.
      await library.expectMenuShowsItem(menu, "Delete");
      await library.deleteFromRowMenu(menu, name);
    });
  }
});
